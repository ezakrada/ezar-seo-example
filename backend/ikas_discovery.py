"""Owned ikas sitemap FILE lifecycle; accepted submissions and unknown creates are durable."""
import hashlib
import json
import re
import secrets
import time
from datetime import datetime, timezone
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup

from .db import db, dump, now
from .network import NetworkError

SITEMAP_FILE = 'ezar-seo-sitemap.xml'
V1_URL = 'https://api.myikas.com/api/v1/admin/graphql'
LIST_QUERY = 'query EZAR.TRDiscoveryFiles($storefrontId:String){listStorefrontJSScript(storefrontId:$storefrontId){id name fileName storefrontId contentType isActive deleted updatedAt}}'
NS = '{http://www.sitemaps.org/schemas/sitemap/0.9}'


def _ikas():
    from . import ikas
    return ikas


def _files(site, *, include_body=False):
    ikas = _ikas()
    try:
        query = LIST_QUERY.replace(' updatedAt}', ' updatedAt scriptContent}') if include_body else LIST_QUERY
        payload = {'query': query, 'variables': {'storefrontId': site['ikasStorefrontId']}}
        headers = {'Authorization': 'Bearer ' + ikas.Client(site).access_token()}
        if include_body:
            # v1 exposes no single-FILE filter. Keep the exceptional native
            # body acknowledgement bounded without the ordinary 3 MB cap that
            # would stop a growing history of otherwise valid owned articles.
            response = ikas.request(V1_URL,'POST',dump(payload).encode(),{**headers,'Content-Type':'application/json','Accept':'application/json'},timeout=25,max_bytes=64_000_000)
            result = json.loads(response['body'])
        else:
            result = ikas.json_request(V1_URL,payload,headers,timeout=15)
        values = result.get('data', {}).get('listStorefrontJSScript') if isinstance(result, dict) and not result.get('errors') else None
        if not isinstance(values, list) or len(values) > 2000 or any(not isinstance(value, dict) for value in values):
            raise ValueError
        return values
    except Exception:
        raise NetworkError('İkas sitemap dosya kimlikleri güvenle okunamadı; dosya yazılmadı.') from None


def _identity(site, data):
    ikas = _ikas()
    from .ikas_render import sitemap_settings
    settings = sitemap_settings(site)
    if data.get('kind') != 'sitemap' or data.get('fingerprint') != ikas._fingerprint(site) or data.get('format','xml') != settings['format'] or data.get('fileName') != settings['fileName'] or data.get('url') != site['url'].rstrip('/') + '/' + settings['fileName']:
        raise ValueError('Sitemap kaydı bu güncel mağaza ve dosyayla eşleşmiyor.')


def _native(site, data, values):
    from .ikas_render import sitemap_settings
    filename = sitemap_settings(site)['fileName']
    matches = [value for value in values if value.get('id') == data.get('scriptId')]
    if len(matches) != 1:
        raise ValueError('Bilinen sitemap FILE kimliği tekil olarak doğrulanamadı.')
    record = matches[0]
    if record.get('storefrontId') != site['ikasStorefrontId'] or record.get('contentType') != 'FILE' or record.get('fileName') != filename or record.get('deleted') is not False or record.get('isActive') is not True or record.get('name') != 'EZAR.TR SEO ' + data['contentId']:
        raise ValueError('Sitemap native kimliği değişmiş; ilgisiz FILE kaydı güncellenmedi.')
    if any(value.get('id') != record['id'] and value.get('fileName') == filename and not value.get('deleted') for value in values):
        raise ValueError('Aynı isimde birden fazla native sitemap bulundu; dosya güncellenmedi.')
    return record


def _hub_proof(site, url):
    ikas = _ikas()
    page = ikas.request(url, timeout=15, max_bytes=2_000_000)
    if page['status'] != 200 or page['url'] != url or 'text/html' not in page['headers'].get('content-type', '').lower():
        raise NetworkError('İçerik merkezi henüz gerçek HTML olarak doğrulanmadı; sitemap bekliyor.')
    soup = BeautifulSoup(page['body'], 'html.parser')
    canonicals = soup.find_all('link', rel='canonical')
    marker = soup.find('meta', attrs={'name': 'ezar-seo-content-id'})
    heading = soup.find('h1')
    directives = [str(value.get('content', '')) for value in soup.find_all('meta') if str(value.get('name', '')).lower() in ('robots', 'googlebot', 'bingbot')]
    directives.append(page['headers'].get('x-robots-tag', ''))
    if len(canonicals) != 1 or canonicals[0].get('href') != url or not marker or marker.get('content') != 'ezar-seo-hub-index' or not heading or heading.get_text(' ', strip=True) != 'İçerik merkezi' or any(re.search(r'\b(?:noindex|none)\b', value, re.I) for value in directives):
        raise NetworkError('İçerik merkezinin canonical/indeksleme kimliği sitemap için doğrulanmadı.')


def _version_time(value):
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value) / 1000 if float(value) > 10_000_000_000 else float(value)
        return datetime.fromisoformat(str(value).replace('Z','+00:00')).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def _items(site, values, previous_proofs):
    ikas = _ikas()
    hub = ikas._row(site['id'], 'hub:' + ikas._fingerprint(site))
    if not hub or not hub['data'].get('scriptId'):
        raise NetworkError('Bilinen içerik merkezi FILE kaydı olmadan sitemap oluşturulmaz.')
    hub_url = site['url'].rstrip('/') + '/' + ikas.HUB_FILE
    _hub_proof(site, hub_url)
    articles = ikas._verified_articles(site)
    records_by_id = {}
    for record in values:
        records_by_id.setdefault(record.get('id'), []).append(record)
    started = time.monotonic()
    eligible, proofs = [], {}
    for value in articles:
        matches = records_by_id.get(value.get('scriptId'), [])
        if len(matches) != 1:
            raise ValueError('Bilinen makalenin native FILE kimliği tekil doğrulanamadı; eksik harita yazılmadı.')
        record = matches[0]
        if record.get('deleted') is True or record.get('isActive') is False:
            continue
        if record.get('storefrontId') != site['ikasStorefrontId'] or record.get('contentType') != 'FILE' or record.get('fileName') != value.get('fileName') or record.get('deleted') is not False or record.get('isActive') is not True or value.get('url') != site['url'].rstrip('/') + '/' + str(value.get('fileName')):
            raise ValueError('Makale native kimliği bu mağaza ve canonical dosyayla eşleşmiyor.')
        digest = hashlib.sha256(dump(value['item']).encode()).hexdigest()
        version = record.get('updatedAt')
        previous = previous_proofs.get(value['url'], {})
        native_time = _version_time(version)
        verified_time = _version_time(value.get('verifiedAt'))
        unchanged = native_time is not None and (
            previous.get('itemHash') == digest and previous.get('nativeVersion') == version
            or value.get('verifiedItemHash') == digest and value.get('nativeUpdatedAt') == version
            or not value.get('verifiedItemHash') and verified_time is not None and native_time <= verified_time
        )
        if time.monotonic() - started > 60:
            raise NetworkError('Sitemap yayın kanıtları bu geçişte tamamlanmadı; eksik harita yazılmadı.')
        if not unchanged:
            ikas._verify_html(site, value['url'], value['contentId'], value['item']['title'], value['item']['html'])
        proofs[value['url']] = {'itemHash': digest, 'nativeVersion': version, 'verifiedAt': previous.get('verifiedAt') if unchanged and previous else value.get('verifiedAt') if unchanged else now()}
        eligible.append(value)
    items = [{**value['item'], 'siteId': site['id'], 'url': value['url'], 'verified': True, 'status': 'published'} for value in eligible]
    # A disabled managed FILE must not be re-adopted through a stale hub link.
    # Reserve every owned URL, including records deliberately excluded above.
    items.extend(ikas._external_hub_items(site, hub['data'], {value['url'] for value in articles}))
    ikas._assert_current(site)
    return items, hub_url, proofs


def _verify(site, data, xml):
    ikas = _ikas()
    try:
        text_format = data.get('format','xml') == 'text'
        response = ikas.request(data['url'], timeout=20, max_bytes=2_000_000)
        headers = response['headers']
        mime = headers.get('content-type', '').split(';', 1)[0].strip().lower()
        body = response['body']
        if response['status'] != 200 or response['url'] != data['url'] or mime not in (('text/plain',) if text_format else ('application/xml', 'text/xml')) or 'attachment' in headers.get('content-disposition', '').lower() or body != xml.encode('utf-8') or re.search(br'<!\s*(?:DOCTYPE|ENTITY)\b', body, re.I):
            raise ValueError
        urls = body.decode('utf-8').splitlines() if text_format else []
        from .ikas_render import _owned_url
        if not text_format:
            document = ET.fromstring(body)
            if document.tag != NS + 'urlset':
                raise ValueError
            for element in document:
                locations = element.findall(NS + 'loc')
                if element.tag != NS + 'url' or len(locations) != 1 or not locations[0].text:
                    raise ValueError
                urls.append(locations[0].text)
        for url in urls:
            if _owned_url(url, site['url']) != url:
                raise ValueError
        if not urls or len(urls) != len(set(urls)) or sorted(urls) != sorted(data['urls']):
            raise ValueError
        return urls
    except Exception:
        raise NetworkError('İkas sitemap henüz doğru MIME, tam gövde ve kendi URL kayıtlarıyla doğrulanamadı.') from None


def _lease(site, key, old):
    token = secrets.token_hex(16)
    with db() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('SELECT * FROM ikas_publications WHERE site_id=? AND publication_key=?', (site['id'], key)).fetchone()
        if not row or row['updated_at'] != old['updated_at']:
            raise NetworkError('Sitemap başka bir işlemde değişti; güncel kayıt tekrar okunacak.')
        data = json.loads(row['data'])
        _identity(site, data)
        if row['status'] == 'updating' and (datetime.now(timezone.utc) - datetime.fromisoformat(row['updated_at'])).total_seconds() < 90:
            raise NetworkError('Sitemap başka bir işte güncelleniyor; tekrar kontrol edilecek.')
        data['lease'] = token
        con.execute("UPDATE ikas_publications SET data=?,status='updating',updated_at=? WHERE site_id=? AND publication_key=?", (dump(data), now(), site['id'], key))
    return data, token


def _save(site, key, data, status, token):
    with db() as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('SELECT data FROM ikas_publications WHERE site_id=? AND publication_key=?', (site['id'], key)).fetchone()
        current = json.loads(row['data']) if row else {}
        if current.get('lease') != token:
            raise NetworkError('Sitemap işlem kilidi değişti; eski sonuç uygulanmadı.')
        con.execute('UPDATE ikas_publications SET data=?,status=?,updated_at=? WHERE site_id=? AND publication_key=?', (dump(data), status, now(), site['id'], key))


def _acknowledge_submission(site, data, version, hash_field, pending_field, previous_field):
    """v2 UPDATE can return the old updatedAt; v1 content is the acknowledgement.

    Only the exact owned FILE and pre-journaled body may advance its native
    version. Public CDN bytes cannot prove that an intervening native edit is
    absent. Ordinary unchanged runs keep their metadata-only read.
    """
    intent = data.get('nativeSubmission')
    if not isinstance(intent,dict) and data.get(pending_field):
        # Legacy versions already persisted this exact hash before UPDATE.
        # Give that durable intent the same native proof, never public-only
        # version adoption while a competing editor may be hidden by the CDN.
        intent = {'bodyHash':data[pending_field],'beforeNativeVersion':data.get('nativeUpdatedAt')}
    if not isinstance(intent,dict):
        return False
    expected = intent.get('bodyHash')
    if not isinstance(expected,str) or not re.fullmatch(r'[a-f0-9]{64}',expected):
        raise ValueError('Sitemap gönderim kanıtı geçerli değil; native sürüm değiştirilmedi.')
    native_time = _version_time(version)
    before_time = _version_time(intent.get('beforeNativeVersion'))
    if native_time is None or before_time is None or native_time <= before_time:
        raise NetworkError('Sitemap UPDATE native sürüm onayı bekliyor; ikinci UPDATE yapılmadı.')
    record = _native(site,data,_files(site,include_body=True))
    if record.get('updatedAt') != version:
        raise NetworkError('Sitemap native sürümü onay sırasında değişti; tekrar okunacak.')
    body = record.get('scriptContent')
    if not isinstance(body,str) or len(body.encode('utf-8')) > 2_000_000 or hashlib.sha256(body.encode('utf-8')).hexdigest() != expected:
        raise ValueError('Sitemap native içeriği beklenen gönderimden farklı; dışarıdaki düzenleme ezilmedi.')
    if data.get(hash_field) != expected:
        data[previous_field] = data.get(hash_field)
        data[hash_field] = expected
    data['nativeUpdatedAt'] = version
    if data.get(pending_field) == expected:
        data.pop(pending_field,None)
    data['lastNativeAcknowledgement'] = {'bodyHash':expected,'nativeVersion':version,'verifiedAt':now()}
    data.pop('nativeSubmission',None)
    return True


def sync(site):
    from .ikas_render import render_sitemap, render_text_sitemap, sitemap_settings, sitemap_urls
    ikas = _ikas()
    ikas._assert_current(site)
    if not ikas.file_ready(site):
        raise ValueError('Sitemap için güncel İkas FILE yetkisi gereklidir.')
    fingerprint = ikas._fingerprint(site)
    settings = sitemap_settings(site)
    filename, text_format = settings['fileName'], settings['format'] == 'text'
    hash_field, pending_field, previous_field = ('submittedTextHash','pendingTextHash','previousSubmittedTextHash') if text_format else ('submittedXmlHash','pendingXmlHash','previousSubmittedXmlHash')
    accepted_mimes = ('text/plain',) if text_format else ('application/xml','text/xml')
    key = settings['keyPrefix'] + fingerprint
    old = ikas._row(site['id'], key)
    if old:
        _identity(site, old['data'])
        if not old['data'].get('scriptId'):
            raise ikas.UncertainPublication('Önceki sitemap CREATE sonucu belirsiz; ikinci dosya oluşturulmadı.')
    values = _files(site)
    items, hub_url, proofs = _items(site, values, old['data'].get('articleProofs', {}) if old else {})
    xml = (render_text_sitemap if text_format else render_sitemap)(site, items, hub_url, hub_verified=True)
    desired = hashlib.sha256(xml.encode('utf-8')).hexdigest()
    urls = sorted(sitemap_urls(site, items, hub_url, hub_verified=True))
    if not old:
        if any(value.get('fileName') == filename and not value.get('deleted') for value in values):
            raise ValueError('Sitemap dosya adı zaten native bir kayıtta kullanılıyor; otomatik sahiplenilmedi.')
        url = site['url'].rstrip('/') + '/' + filename
        try:
            public = ikas.request(url, timeout=15, max_bytes=2_000_000)
        except NetworkError as exc:
            if not re.search(r'\bHTTP (?:404|410)\b', str(exc)):
                raise
        else:
            if public['status'] not in (404, 410):
                raise ValueError('Sitemap adresinde önceden içerik bulunuyor; dosya değiştirilmedi.')
        data = {'kind': 'sitemap', 'format':settings['format'], 'fingerprint': fingerprint, 'fileName': filename, 'contentId': 'ezar-seo-sitemap-' + hashlib.sha256(site['id'].encode()).hexdigest()[:12] + ('-text' if text_format else ''), 'url': url, hash_field: desired, 'urls': urls, 'verified': False, 'articleProofs': proofs}
        data, first = ikas._claim(site, key, {'fingerprint': fingerprint}, data)
        if not first:
            raise NetworkError('Sitemap başka bir işlemde kaydedildi; bilinen kayıt tekrar okunacak.')
        data = ikas._create(site, ikas.Client(site), key, data, xml)
        token = None
    else:
        data, token = _lease(site, key, old)
        try:
            record = _native(site, data, values)
            version = record.get('updatedAt')
            if _acknowledge_submission(site,data,version,hash_field,pending_field,previous_field):
                _save(site,key,data,'updating',token)
            known_versions = [data.get('nativeUpdatedAt'), data.get('previousNativeUpdatedAt')]
            native_version_changed = data.get('nativeUpdatedAt') is not None and version not in known_versions
            if native_version_changed and not data.get(pending_field):
                raise ValueError('Native sitemap sürümü dışarıdan değişmiş; dosya ezilmedi.')
            if data.get(hash_field) != desired:
                current = ikas.request(data['url'], timeout=15, max_bytes=2_000_000)
                if current['status'] != 200 or current['url'] != data['url'] or current['headers'].get('content-type','').split(';',1)[0].strip().lower() not in accepted_mimes:
                    raise NetworkError('Mevcut site haritası gövdesi güvenle okunamadı; bilinen FILE güncellenmedi.')
                native_hash = hashlib.sha256(current['body']).hexdigest()
                owned_hashes = {value for value in (data.get(hash_field), data.get(pending_field), data.get(previous_field)) if value}
                if native_hash != desired and native_hash not in owned_hashes:
                    raise ValueError('Mevcut site haritası içeriği dışarıdan değişmiş; dosya ezilmedi.')
                if native_hash != desired:
                    if native_version_changed and data.get(pending_field) and native_hash != data[pending_field]:
                        raise NetworkError('Önceki sitemap UPDATE sonucu native sürümde değişmiş; beklenen gövde görünmeden ikinci UPDATE yapılmadı.')
                    if native_version_changed and native_hash == data.get(pending_field):
                        data['nativeUpdatedAt'] = version
                    data[pending_field] = desired
                    data['nativeSubmission'] = {'bodyHash':desired,'beforeNativeVersion':version,'submittedAt':now()}
                    _save(site, key, data, 'updating', token)
                    ikas._assert_current(site)
                    client = ikas.Client(site)
                    client.file(data, xml, data['scriptId'])
                    data['previousNativeUpdatedAt'] = data.get('nativeUpdatedAt')
                    data['nativeUpdatedAt'] = getattr(client, 'last_file_record', {}).get('updatedAt')
                else:
                    data['nativeUpdatedAt'] = version
                data[previous_field] = data.get(hash_field)
                data[hash_field] = desired
            data.pop(pending_field, None)
            data.update(urls=urls, verified=False, articleProofs=proofs)
            _save(site, key, data, 'created', token)
        except Exception:
            _save(site, key, data, 'pending', token)
            raise
    _verify(site, data, xml)
    ikas._assert_current(site)
    data.update(verified=True, verifiedAt=now(), count=len(urls))
    if token:
        _save(site, key, data, 'verified', token)
    else:
        ikas._save_row(site['id'], key, data, 'verified')
    return {'state': 'verified', 'verified': True, 'url': data['url'], 'count': len(urls), 'fingerprint': fingerprint, 'fileName': filename, 'format':settings['format']}
