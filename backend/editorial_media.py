"""Source-aware editorial media: a site's branding is never article artwork.

No stock URL, logo fallback or image synthesis lives here. A public observation
or an explicit product-catalogue association supplies automatic media evidence.
Absence of that evidence is a normal, text-only editorial outcome.
"""
import json
import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

VERSION = 1
BRAND = re.compile(r"logo|favicon|brandmark|wordmark|apple[-_]?touch[-_]?icon|android[-_]?chrome|(?:^|[/\W_])(?:site[-_]?icon|brand[-_]?icon|social[-_]?(?:card|share)|default[-_]?(?:og|image)|placeholder|no[-_]?image|spacer|payment[-_]?(?:icon|logo)|whatsapp|instagram|facebook)(?:$|[/\W_])",re.I)
CHROME = re.compile(r"(?:^|[\s_-])(?:header|footer|navbar|navigation|branding|brand|logo|site-logo|site-branding|social|payment)(?:$|[\s_-])",re.I)
CONTENT = re.compile(r"(?:^|[\s_-])(?:article|entry|post|editorial|blog|product|gallery|service)(?:$|[\s_-])",re.I)
TRANSFORM = {"w","width","h","height","q","quality","fit","crop","format","fm","auto","dpr"}
PUBLIC_ROLES = {"article","product","service"}


def _own_page(site,url):
    try:
        first,second=urlsplit(site['url']),urlsplit(url)
        return (first.scheme,first.hostname,first.port or (443 if first.scheme=='https' else 80))==(second.scheme,second.hostname,second.port or (443 if second.scheme=='https' else 80))
    except (TypeError,ValueError):return False


def _plain(value):
    return ''.join(char for char in unicodedata.normalize('NFKD',str(value or '').casefold()) if not unicodedata.combining(char))


def asset_key(url):
    try:
        parsed=urlsplit(str(url or ''))
        query=urlencode(sorted((key,value) for key,value in parse_qsl(parsed.query,keep_blank_values=True) if key.casefold() not in TRANSFORM and not key.casefold().startswith('utm_')))
        return urlunsplit((parsed.scheme.lower(),parsed.netloc.lower(),unquote(parsed.path),query,''))
    except ValueError:
        return ''


def _url(value,base):
    if not isinstance(value,str) or not value.strip():return ''
    target=urljoin(base,value.strip())
    try:
        parsed=urlsplit(target)
        if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password:return ''
    except ValueError:
        return ''
    return target[:2000]


def _number(value):
    match=re.match(r'^\s*(\d{1,6})(?:px)?\s*$',str(value or ''))
    return int(match[1]) if match else None


def unsuitable(url, *, alt='', width=None, height=None):
    if BRAND.search(_plain(unquote(str(url or '')))) or BRAND.search(_plain(alt)):
        return 'branding_or_placeholder'
    if width and height:
        if width<240 or height<160:return 'thumbnail_or_icon'
        if width/height>3.5 or height/width>3.5:return 'banner_or_strip'
    return None


def _schema_urls(value,base):
    if isinstance(value,str):return [_url(value,base)]
    if isinstance(value,list):return [url for item in value[:15] for url in _schema_urls(item,base)]
    if isinstance(value,dict):return [_url(value.get('contentUrl') or value.get('url'),base)]
    return []


def extract(soup,page_url, *, page_type='page'):
    """Inspect the complete document before header/footer removal destroys role."""
    candidates,brands=[],set()
    root_page=not urlsplit(page_url).path.strip('/')
    def add(url,role,source,alt='',width=None,height=None):
        if not url:return
        reason=unsuitable(url,alt=alt,width=width,height=height)
        if reason=='branding_or_placeholder':brands.add(asset_key(url))
        if reason:return
        candidates.append({'url':url,'role':role,'source':source,'sourcePage':page_url,'alt':str(alt or '')[:300],'width':width,'height':height})
    for icon in soup.find_all('link',href=True):
        if any('icon' in str(rel).lower() for rel in icon.get('rel',[])):
            if url:=_url(icon['href'],page_url):brands.add(asset_key(url))
    def visit(value,depth=0):
        if depth>12:return
        if isinstance(value,list):
            for child in value[:100]:visit(child,depth+1)
        elif isinstance(value,dict):
            types=value.get('@type',[])
            types={str(item).rsplit('/',1)[-1].casefold() for item in (types if isinstance(types,list) else [types])}
            if types.intersection({'organization','localbusiness','corporation','brand','website'}):
                brands.update(asset_key(url) for url in _schema_urls(value.get('logo'),page_url) if url)
            role='product' if 'product' in types else 'article' if types.intersection({'article','blogposting','newsarticle','techarticle','howto'}) else 'service' if 'service' in types else None
            if role:
                for url in _schema_urls(value.get('image'),page_url):add(url,role,'structured_data',str(value.get('name') or value.get('headline') or ''))
            for child in value.values():
                if isinstance(child,(dict,list)):visit(child,depth+1)
    for script in soup.find_all('script',type=re.compile(r'application/ld\+json',re.I))[:30]:
        try:visit(json.loads(script.string or script.get_text()))
        except (ValueError,TypeError,RecursionError):pass
    for image in soup.find_all('img')[:150]:
        raw=image.get('data-src') or image.get('data-lazy-src') or image.get('src')
        url=_url(raw,page_url)
        if not url:continue
        parents=[image]+list(image.parents)[:12]
        labels=[' '.join([str(node.get('id') or ''),' '.join(node.get('class') or [])]) for node in parents if getattr(node,'attrs',None) is not None]
        is_brand=bool(image.get('itemprop')=='logo' or any(getattr(node,'name',None) in ('footer','nav') or (getattr(node,'name',None)=='header' and not node.find_parent(['main','article'])) for node in parents) or any(CHROME.search(label) and not CONTENT.search(label) for label in labels))
        if is_brand:
            brands.add(asset_key(url));continue
        if any(node.has_attr('hidden') or str(node.get('aria-hidden','')).lower()=='true' or re.search(r'display\s*:\s*none|visibility\s*:\s*hidden',str(node.get('style','')),re.I) for node in parents if getattr(node,'attrs',None) is not None):continue
        in_article=any(getattr(node,'name',None)=='article' for node in parents)
        in_main=any(getattr(node,'name',None)=='main' for node in parents)
        in_content=any(CONTENT.search(label) for label in labels)
        if not (in_article or ((in_main or in_content) and not root_page)):
            if unsuitable(url,alt=image.get('alt',''))=='branding_or_placeholder':brands.add(asset_key(url))
            continue
        role='product' if page_type=='product' else 'service' if page_type=='service' else 'article'
        add(url,role,'article_dom' if in_article else 'main_content',image.get('alt',''),_number(image.get('width')),_number(image.get('height')))
    deduplicated=[]
    used=set()
    for candidate in candidates:
        key=asset_key(candidate['url'])
        if key in brands or key in used:continue
        used.add(key);deduplicated.append(candidate)
    deduplicated.sort(key=lambda row:(row['role']!='product',row['source']!='structured_data',-(row.get('width') or 0)*(row.get('height') or 0)))
    # OG is recorded for audit only. It never creates an editorial candidate.
    og=soup.find('meta',property=re.compile(r'^og:image(?::url)?$',re.I))
    return {'version':VERSION,'sourcePage':page_url,'candidates':deduplicated[:20],'brandImages':sorted(brands)[:100],'ogImage':_url(og.get('content'),page_url) if og else '','selectedUrl':deduplicated[0]['url'] if deduplicated else ''}


def brand_assets(site,pages):
    brands=set()
    generic={}
    for page in pages:
        if not isinstance(page,dict) or not _own_page(site,page.get('url')):continue
        meta=page.get('meta') if isinstance(page.get('meta'),dict) else {}
        media=meta.get('editorialMedia') if isinstance(meta.get('editorialMedia'),dict) else {}
        brands.update(asset_key(url) for url in media.get('brandImages',[]) if isinstance(url,str))
        for key in ('logo','logoUrl','brandLogo','favicon','faviconUrl'):
            if isinstance(meta.get(key),str):brands.add(asset_key(urljoin(site['url'],meta[key])))
        image=page.get('image')
        if isinstance(image,str) and image and page.get('type','page') not in ('product','article','blog','service') and not media:
            generic.setdefault(asset_key(image),set()).add(page.get('url'))
    # Legacy OG-only templates often repeat an opaque brand asset. A repeated
    # generic-page image supplies no page-specific editorial or product proof.
    brands.update(key for key,urls in generic.items() if len(urls)>1)
    return {key for key in brands if key}


def candidates(site,pages):
    """Return only own-site source associations, retaining genuine CDN URLs."""
    own=[page for page in pages if isinstance(page,dict) and isinstance(page.get('url'),str) and _own_page(site,page['url']) and page.get('active') is not False and page.get('status') not in ('retired','inactive','deleted','unpublished')]
    brands=brand_assets(site,own)
    result=[]
    for page in own:
        meta=page.get('meta') if isinstance(page.get('meta'),dict) else {}
        media=meta.get('editorialMedia') if isinstance(meta.get('editorialMedia'),dict) else {}
        if media.get('version')==VERSION and media.get('sourcePage')==page['url']:
            values=[row for row in media.get('candidates',[]) if isinstance(row,dict) and row.get('sourcePage')==page['url'] and row.get('role') in PUBLIC_ROLES]
        else:
            # Authenticated product catalogues explicitly associate the image
            # with a product. Old crawler OG metadata is never such proof.
            image=meta.get('ikasCatalogImage') or page.get('image')
            catalog=page.get('type')=='product' and page.get('source') not in ('crawl','published')
            values=[{'url':image,'role':'product','source':'product_catalog','sourcePage':page['url'],'alt':page.get('title','')}] if catalog and isinstance(image,str) and image else []
        catalog_image=meta.get('ikasCatalogImage') or meta.get('catalogImage')
        if page.get('type')=='product' and isinstance(catalog_image,str) and catalog_image and (meta.get('ikasCatalogProduct') or isinstance(meta.get('authoritativeCatalog'),dict)):
            values=values+[{'url':catalog_image,'role':'product','source':'product_catalog','sourcePage':page['url'],'alt':page.get('title','')}]
        for value in values:
            url=_url(value.get('url'),page['url'])
            if url and asset_key(url) not in brands and not unsuitable(url,alt=value.get('alt',''),width=_number(value.get('width')),height=_number(value.get('height'))):
                result.append({**value,'url':url})
    return result


def filter_model_pages(site,model_pages,source_pages):
    trusted={(row['sourcePage'],asset_key(row['url'])) for row in candidates(site,source_pages)}
    result=[]
    for page in model_pages:
        row=dict(page)
        if (page['url'],asset_key(page.get('image'))) not in trusted:row['image']=''
        result.append(row)
    return result


def apply_policy(site,pages,payload, *, strict=False, generated=False):
    """Clean new drafts; reject unsafe legacy mutations before external writes.

    A manually curated HTTPS photo stays possible, but known branding and
    placeholders never become editorial covers or inline article images.
    Automatic media must additionally come from a cited, observed source.
    """
    automatic=payload.get('origin')=='ai' or generated
    rows=candidates(site,pages)
    cited={row.get('url') if isinstance(row,dict) else row for row in payload.get('sources',[]) if isinstance(row,(str,dict))}
    trusted={asset_key(row['url']):row for row in rows if not automatic or row['sourcePage'] in cited}
    brands=brand_assets(site,pages)
    observed={asset_key(page.get('image')) for page in pages if page.get('image')}
    for page in pages:
        meta=page.get('meta') if isinstance(page.get('meta'),dict) else {}
        media=meta.get('editorialMedia') if isinstance(meta.get('editorialMedia'),dict) else {}
        observed.update(asset_key(row.get('url')) for row in media.get('candidates',[]) if isinstance(row,dict))
    def reason(url):
        if unsuitable(url) or asset_key(url) in brands:return 'branding_or_placeholder'
        if automatic and asset_key(url) not in trusted:return 'unverified_editorial_source'
        return None
    output=dict(payload)
    cover=str(payload.get('coverImage') or '').strip()
    removed=[]
    if cover and (why:=reason(cover)):
        if strict:raise ValueError('Kapak görseli editoryal kullanıma uygun değil; logo, genel OG veya doğrulanmamış görsel yerine gerçek içerik görseli seçin ya da kapağı kaldırın.')
        if generated and why=='unverified_editorial_source' and asset_key(cover) not in observed:
            raise ValueError('AI doğrulanmamış bir görsel üretti; içerik kaydedilmedi.')
        removed.append({'field':'coverImage','reason':why})
        cover=''
    soup=BeautifulSoup(str(payload.get('html') or ''),'html.parser')
    for image in list(soup.find_all('img',src=True)):
        target=urljoin(site['url'],image['src'])
        if why:=reason(target):
            if strict:raise ValueError('Yazı içinde logo veya doğrulanmamış editoryal görsel kullanılamaz; görseli kaldırın ya da gerçek kaynak görseli seçin.')
            if generated and why=='unverified_editorial_source' and asset_key(target) not in observed:
                raise ValueError('AI içerik içinde doğrulanmamış bir görsel kullandı.')
            removed.append({'field':'html','reason':why})
            image.decompose()
    for figure in list(soup.find_all('figure')):
        if not figure.find(['img','video','picture']):figure.decompose()
    output.update(coverImage=cover,html=str(soup))
    proof=trusted.get(asset_key(cover)) if cover else None
    previous=payload.get('mediaAudit') if isinstance(payload.get('mediaAudit'),dict) else {}
    prior=previous.get('removed') if isinstance(previous.get('removed'),list) else []
    output['mediaAudit']={'version':VERSION,'coverState':'verified' if proof else 'manual' if cover else 'text_only','coverSourcePage':proof.get('sourcePage') if proof else None,'removed':(prior+removed)[-20:]}
    return output
