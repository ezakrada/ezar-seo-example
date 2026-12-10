"""Conservative automatic-copy checks for claims a clipped source cannot prove.

These checks do not certify every statement as true. They prevent the observed
failure mode: turning an incomplete reading into a claim that the shop omits
information, or deriving machine counts from a package's marketed name.
"""
import re
import unicodedata
from html import unescape
from urllib.parse import unquote

from bs4 import BeautifulSoup


def prepare_article(payload):
    """Normalize presentation without adding claims or changing product facts."""
    result=dict(payload)
    soup=BeautifulSoup(str(payload.get('html') or ''),'html.parser')
    title=_plain(BeautifulSoup(str(payload.get('title') or ''),'html.parser').get_text(' ',strip=True))
    for node in list(soup.find_all()):
        if node.name and (node.has_attr('hidden') or str(node.get('aria-hidden','')).lower()=='true' or re.search(r'display\s*:\s*none|visibility\s*:\s*hidden',str(node.get('style','')),re.I)):
            node.decompose()
    for heading in list(soup.find_all(['h1','h2','h3','h4'])):
        text=heading.get_text(' ',strip=True)
        if not text or (not heading.find_previous(['p','h2','h3','h4','ul','ol']) and _plain(text)==title):
            heading.decompose()
        elif heading.name=='h1':heading.name='h2'
    first=soup.find(['p','h2','h3','h4'])
    if first and first.name=='p' and _plain(first.get_text(' ',strip=True))==title and not first.find(['a','img']):first.decompose()
    for paragraph in list(soup.find_all('p')):
        if not paragraph.get_text(' ',strip=True) and not paragraph.find('img'):
            paragraph.decompose();continue
        # Rich inline links/formatting stay intact; split plain overlong prose.
        if paragraph.find() or len(paragraph.get_text().split())<=180:continue
        tokens=re.findall(r'\S+\s*',paragraph.get_text())
        chunk=[]
        for index,token in enumerate(tokens):
            chunk.append(token)
            if (len(chunk)>=100 and re.search(r'[.!?][\"\'”’)]*\s*$',token)) or len(chunk)>=150 or index==len(tokens)-1:
                part=soup.new_tag('p');part.string=''.join(chunk).strip();paragraph.insert_before(part);chunk=[]
        paragraph.decompose()
    result['html']=str(soup)
    return result


def validate_generated_structure(payload, *, require_reader_structure=False):
    html=str(payload.get('html') or '')
    # HTML does not use JSON-style backslashes to delimit attributes. Check
    # before parsers/sanitizers can silently discard a malformed destination.
    for tag in re.findall(r'<a\b[^>]*>',html,re.I):
        for attribute in re.finditer(r'''\s+([^\s=<>/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?''',tag):
            if attribute.group(1).lower()!='href':continue
            value=next((part for part in attribute.groups()[1:] if part is not None),'')
            if '\\' in value or unquote(unescape(value)).lstrip().startswith(('"',"'")):
                raise ValueError('AI bağlantısı hatalı kaçış veya kodlanmış tırnak içeriyor; HTML href değeri doğrudan doğrulanmış adres olmalıdır.')
    soup=BeautifulSoup(html,'html.parser')
    text=soup.get_text('\n',strip=True)
    if re.search(r'```|(?:^|\n)\s*#{1,6}\s+\S|\*\*[^*\n]+\*\*',text):
        raise ValueError('AI yazısı ham Markdown yerine tamamlanmış HTML paragrafları ve anlamlı bölüm başlıkları içermelidir.')
    if re.search(r'\b(?:bu|verilen|paylasilan)\s+veri\s+seti\b|\bverilen\s+kaynak\s+paketi\b|\bbir\s+yapay\s+zeka\s+(?:modeli\s+)?olarak\b',_plain(text)):
        raise ValueError('Yazı okuyucuya konuyu anlatmalıdır; veri seti, kaynak paketi veya model sürecini anlatan editoryal taslak yayınlanamaz.')
    if require_reader_structure:
        _validate_reader_structure(soup)


def _validate_reader_structure(document):
    """Presentation requirements for a new generated response, not old posts.

    These checks establish visible structure, not factual correctness or an AI
    platform's endorsement. Genuine short section labels and optional FAQs stay
    valid; hidden text and empty headings cannot satisfy the contract.
    """
    soup=BeautifulSoup(str(document),'html.parser')
    for node in list(soup.find_all()):
        if node.name and (node.name in ('script','style','template','noscript') or node.has_attr('hidden') or str(node.get('aria-hidden','')).lower()=='true' or re.search(r'display\s*:\s*none|visibility\s*:\s*hidden',str(node.get('style','')),re.I)):
            node.decompose()
    blocks=[node for node in soup.find_all(['p','h2','h3','h4','ul','ol','table','blockquote']) if node.get_text(' ',strip=True)]
    if not blocks or blocks[0].name!='p' or not 25<=len(blocks[0].get_text(' ',strip=True).split())<=120:
        raise ValueError('Yeni yazı ilk bölümden önce okuyucunun sorusunu yanıtlayan 25–120 kelimelik görünür bir giriş paragrafı içermelidir.')
    sections=[]
    for node in soup.find_all(['h2','h3','h4','p','li','td','blockquote']):
        text=node.get_text(' ',strip=True)
        if node.name in ('h2','h3','h4'):
            label=_plain(text)
            if re.fullmatch(r'plan\.(?:geo|aivisibility)|contentbrief(?:\.[a-z]+)?|(?:geo|ai seo|yapay zeka seo)\s+(?:calismasi|optimizasyonu)\s+(?:tamamlandi|uygulandi|yapildi)',label):
                raise ValueError('Okuyucu başlıklarında iç plan alanı veya tamamlanmış GEO/AI SEO işlem etiketi kullanılamaz; konunun gerçek sorusunu açıklayın.')
            if node.name=='h2':
                meaningful=3<=len(text)<=200 and bool(re.search(r'[^\W\d_]',text,re.UNICODE)) and not re.fullmatch(r'(?:bolum|baslik|section|heading)\s*[\d.ivxlcdm:-]*',label)
                sections.append({'label':label if meaningful else '', 'words':0})
        elif sections and not node.find_parent(['p','li','td','blockquote']):
            sections[-1]['words']+=len(text.split())
    if len(soup.get_text(' ',strip=True).split())>=600:
        useful={section['label'] for section in sections if section['label'] and section['words']>=12}
        if len(useful)<2:
            raise ValueError('Yeni kapsamlı yazı farklı soruları veya karar ölçütlerini açıklayan, altında gerçek metin bulunan en az iki anlamlı H2 bölümü içermelidir.')


def validate_local_reader_copy(payload,brief):
    """Keep limited local blogs about customer needs, not our proof workflow.

    Source checks and owner declarations still belong in the generation brief.
    Ordinary catalogue/selection headings, and other editorial intents, are
    unaffected by this narrow check on the visible title and section headings.
    """
    if not isinstance(brief,dict) or brief.get('angle') not in ('business_presence','owner_service_scope'):
        return
    soup=BeautifulSoup(str(payload.get('html') or ''),'html.parser')
    headings=[BeautifulSoup(str(payload.get('title') or ''),'html.parser').get_text(' ',strip=True)]
    headings.extend(node.get_text(' ',strip=True) for node in soup.find_all(['h2','h3']))
    process=re.compile(r'\b(?:hizmet|isletme)\s+beyan\w*\b|\bkatalog(?:u|un|unun)?\s+kapsam\w*\s+degerlendir\w*\b|\bkaynak(?:lar|larin)?\s+dogrula\w*\b')
    if any(process.search(_plain(heading)) for heading in headings):
        raise ValueError('Yerel blogun başlığı ve bölümleri müşterinin ihtiyaç, seçim veya görüşmeye hazırlık sorularını yanıtlamalıdır; hizmet beyanı ya da kaynak doğrulama süreci konu yapılamaz.')


def _plain(value):
    value=str(value or '').casefold().replace('ı','i')
    value=''.join(character for character in unicodedata.normalize('NFKD',value) if not unicodedata.combining(character))
    return re.sub(r'\s+',' ',value).strip()


CONTEXT=re.compile(r'\b(?:urun|sayfa\w*|katalog\w*|teknik|batarya\w*|sarj\w*|parca\w*|bilesen\w*|liste\w*|sayisal|tork|volt\w*|garanti\w*|paket\w*|kutu|bilgi\w*|detay\w*)\b')
ABSENCE=re.compile(r'\b(?:yer\s+alma(?:maktadir|maktadirlar|z|digi|digini|digi\s+icin|yor)|bulunma(?:maktadir|z|digi|digini|yor)|belirtilme(?:mistir|mis|digi|digini|mektedir|misler|yor)|listelenme(?:mistir|mis|digi|digini|mektedir|yor)|aciklanma(?:mistir|mis|digi|digini|mektedir|yor)|sunulma(?:mistir|mis|digi|digini|maktadir|yor)|yazilma(?:mistir|mis|digi|digini|maktadir|yor)|paylasilma(?:mistir|mis|digi|digini|maktadir|yor)|verilme(?:mistir|mis|digi|digini|mektedir|yor)|mevcut\s+degil(?:dir)?|yok(?:tur)?)\b')
EXTRA_COUNT=re.compile(r'\b(?:ekstra|ilave|fazladan)\s+(?:\d+|bir|iki|uc|dort|bes|alti|yedi|sekiz|dokuz|on)\s+(?:adet\s+)?(?:makine|alet|govde|ekipman)\w*\b')
ABSENCE_PRESENT=re.compile(r'\b(?:bulunmuyor|yer almiyor|listelenmiyor|belirtilmiyor|aciklanmiyor|sunulmuyor|verilmiyor|yazilmiyor|paylasilmiyor)\b')


def has_encoding_damage(value):
    """Detect actual replacement/control or common UTF-8-as-single-byte pairs.

    Cyrillic, Turkish accents, and valid international product names themselves
    are not damage. Do not infer an output language from a character's script.
    """
    text=str(value or '')
    if '\ufffd' in text or re.search(r'[\x80-\x9f]',text):
        return True
    return bool(re.search(r'(?:[ÃÂÄÅÐÑ][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192\u02c6\u02dc\u2010-\u203a\u20ac\u2122]|â[€‚„…†‡ˆ‰Š‹ŒŽ‘’“”•–—˜™š›œžŸ])',text))


def validate_automatic_claims(payload):
    if payload.get('origin')!='ai':return
    soup=BeautifulSoup(str(payload.get('html') or ''),'html.parser')
    public_labels=[str(payload.get(key) or '') for key in ('title','metaTitle','excerpt','metaDescription')]
    public_labels.extend(node.get_text(' ',strip=True) for node in soup.find_all(['h1','h2','h3']))
    if any(has_encoding_damage(label) for label in public_labels):
        raise ValueError('AI başlığı veya yayın metaverisi bozuk kodlama karakterleri içeriyor; kaynak metni doğrulanmadan yayınlanamaz.')
    statements=[node.get_text(' ',strip=True) for node in soup.find_all(['p','li','h2','h3','td'])]
    statements.extend(str(payload.get(key) or '') for key in ('title','excerpt','metaDescription'))
    for statement in statements:
        # Inspect individual sentences so a legitimate conditional in another
        # paragraph cannot excuse an unsupported factual absence assertion.
        for sentence in re.split(r'[.!?;\n]+',statement):
            text=_plain(sentence)
            if CONTEXT.search(text) and (ABSENCE.search(text) or ABSENCE_PRESENT.search(text)):
                raise ValueError('AI yazısı eksik kaynak okumasını ürün sayfasında bilgi bulunmadığı iddiasına dönüştüremez; güncel listeyi incelemeyi veya teyit etmeyi önerin.')
            if EXTRA_COUNT.search(text):
                raise ValueError('AI yazısı set adındaki sayılardan ekstra makine veya gövde adedi türetemez; gerçek içerik listelerini karşılaştırın.')
