"""Observed crawler access and bounded, durable IndexNow URL notifications.

Nothing edits robots, templates or customer files. A 200/202 acknowledgement is
not indexing or an AI recommendation. GET reports never make network requests.
"""
import hashlib
import http.client
import fnmatch
import ipaddress
import json
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from . import network
from .db import db, dump, now

ENDPOINT = 'https://api.indexnow.org/indexnow'
MAX_BATCH = 50
MAX_DAILY_URLS = 200
MAX_ATTEMPTS_PER_DAY = 4
CHECK_INTERVAL = 3600
KEY_PROOF_SECONDS = 86400
AGENTS = ('OAI-SearchBot', 'bingbot', 'Claude-SearchBot', 'PerplexityBot', 'Applebot', 'Googlebot')
LIMITATIONS = [
    'HTTP kontrolleri merkezimizin belirtilen User-Agent ile yaptığı isteklerdir; gerçek bot ziyareti veya doğrulanmış bot IP trafiği değildir.',
    'robots.txt ve canlı HTML gözlemi erişim hakkında bilgi verir; indekslenme, AI tarafından alıntılanma veya önerilme kanıtı değildir.',
    'IndexNow 200 yalnız URL bildiriminin alındığını, 202 ise anahtar doğrulamasının beklediğini gösterir; indekslenme garantisi yoktur.',
    'Yalnız bu projenin bilinen, aktif, indekslemeye açık ve kendi HTTPS originindeki URL’leri bildirilir; kısmi taramada görünmeyen sayfa silinmiş sayılmaz.',
    'Bir kontrol en fazla 50 URL, proje başına bir yerel günde en fazla 200 URL gönderir; tekrar denemeleri de bu bütçeyi tüketir.',
    'Canlı HTML User-Agent kontrolü tek örnek sayfaya uygulanır; bütün URL’lerin güncel HTML’i kontrol edilmiş sayılmaz. Bildirimler ayrıca güncel Bingbot robots kurallarından geçer.',
]


def init_schema():
    with db() as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS ai_discovery_configs(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ai_discovery_states(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL DEFAULT '{}',next_check REAL NOT NULL DEFAULT 0,lease_token TEXT,lease_until REAL NOT NULL DEFAULT 0,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ai_discovery_urls(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,binding TEXT NOT NULL,content_hash TEXT NOT NULL,state TEXT NOT NULL,http_status INTEGER,last_submitted_at TEXT NOT NULL,PRIMARY KEY(site_id,url));
        CREATE TABLE IF NOT EXISTS ai_discovery_batches(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,binding TEXT NOT NULL,batch_hash TEXT NOT NULL,status TEXT NOT NULL,data TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,due_at REAL NOT NULL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(site_id,binding,batch_hash));
        CREATE INDEX IF NOT EXISTS ai_discovery_batch_site ON ai_discovery_batches(site_id,status,due_at);
        CREATE TABLE IF NOT EXISTS ai_discovery_daily(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,day TEXT NOT NULL,url_count INTEGER NOT NULL DEFAULT 0,batch_count INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(site_id,day));
        ''')


def _hash(value):
    return hashlib.sha256(dump(value).encode()).hexdigest()


def _origin(value):
    parsed=urlsplit(value)
    if parsed.scheme!='https' or not parsed.hostname or parsed.username or parsed.password or parsed.port not in (None,443):
        raise ValueError('AI keşfi yalnız projenin herkese açık HTTPS adresinde çalışır.')
    host=parsed.hostname.encode('idna').decode().lower()
    try:address=ipaddress.ip_address(host)
    except ValueError:address=None
    if address is not None and not address.is_global:raise ValueError('Özel ağ hedefi kullanılamaz.')
    if host in ('localhost','metadata.google.internal') or host.endswith(('.local','.internal','.localhost')):
        raise ValueError('Özel ağ hedefi kullanılamaz.')
    return 'https://'+('['+host+']' if address is not None and address.version==6 else host)


def _site(con,site_id):
    row=con.execute('SELECT id,data FROM sites WHERE id=?',(site_id,)).fetchone()
    if not row:raise ValueError('Proje bulunamadı.')
    return {**json.loads(row['data']),'id':site_id}


def _key_file_name(config):
    key=config['key']
    filename=config.get('keyFileName',key+'.txt')
    if not isinstance(filename,str) or filename not in (key+'.txt','ezar-seo-indexnow-'+key+'.txt'):
        raise ValueError('IndexNow anahtar dosyası yalnız doğrulanmış iki kök dosya adından biri olabilir.')
    return filename


def ensure_config(site_id):
    """Return a stable PUBLIC verification key; never a tracking/API secret."""
    init_schema()
    with db() as con:
        con.execute('BEGIN IMMEDIATE')
        site=_site(con,site_id);origin=_origin(site['url'])
        row=con.execute('SELECT * FROM ai_discovery_configs WHERE site_id=?',(site_id,)).fetchone()
        config=json.loads(row['data']) if row else {'enabled':True,'indexNowEnabled':False,'key':secrets.token_hex(16),'origin':origin}
        if not re.fullmatch(r'[a-f0-9]{32}',str(config.get('key',''))):raise ValueError('Kalıcı IndexNow anahtarının biçimi geçersiz; otomatik değiştirilmedi.')
        version=row['version'] if row else 1
        if config.get('origin')!=origin:
            config.update(origin=origin,indexNowEnabled=False);version+=1
            con.execute("UPDATE ai_discovery_states SET data='{}',next_check=0,updated_at=? WHERE site_id=?",(now(),site_id))
        if not row or dump(config)!=row['data']:
            con.execute('INSERT INTO ai_discovery_configs VALUES(?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET data=excluded.data,version=excluded.version,updated_at=excluded.updated_at',(site_id,dump(config),version,now()))
        con.execute("INSERT OR IGNORE INTO ai_discovery_states(site_id,updated_at) VALUES(?,?)",(site_id,now()))
    return {**config,'keyLocation':origin+'/'+_key_file_name(config),'version':version}


def _snapshot(con,site_id):
    site=_site(con,site_id)
    row=con.execute('SELECT * FROM ai_discovery_configs WHERE site_id=?',(site_id,)).fetchone()
    config={**json.loads(row['data']),'version':row['version']}
    origin=_origin(site['url'])
    if origin!=config.get('origin'):raise ValueError('Projenin origin adresi değişti; eski keşif ayarları kullanılmadı.')
    config['keyLocation']=origin+'/'+_key_file_name(config)
    return site,config


def _binding(site,config):
    identity=[site['id'],_origin(site['url']),config['key']]
    filename=_key_file_name(config)
    # Keep v28's exact default hash so existing PHP/Node receipts and key proofs
    # remain valid. Only a reviewed alternate FILE creates a different scope.
    if filename!=config['key']+'.txt':identity.append(filename)
    return _hash(identity)


def _current(con,site,config):
    current_site,current_config=_snapshot(con,site['id'])
    if current_config!=config or _origin(current_site['url'])!=_origin(site['url']):
        raise ValueError('Keşif ayarları işlem sırasında değişti; eski sonuç yeni ayarlara yazılmadı.')


def configure(site_id,payload):
    config=ensure_config(site_id)
    if not isinstance(payload,dict) or set(payload)-{'enabled','indexNowEnabled'} or any(not isinstance(value,bool) for value in payload.values()):
        raise ValueError('Keşif ayarları yalnız enabled ve indexNowEnabled mantıksal alanlarını kabul eder.')
    with db() as con:
        con.execute('BEGIN IMMEDIATE');site,current=_snapshot(con,site_id)
        state=json.loads(con.execute('SELECT data FROM ai_discovery_states WHERE site_id=?',(site_id,)).fetchone()['data'])
        if payload.get('indexNowEnabled') and not _key_fresh(state,_binding(site,current)):
            raise ValueError('Önce kökteki anahtar dosyasını yayımlayın ve canlı anahtar kontrolünü tamamlayın; son 24 saatte tam eşleşen doğrulama gerekir.')
        stored={key:current[key] for key in ('enabled','indexNowEnabled','key','origin')}
        if 'keyFileName' in current:stored['keyFileName']=current['keyFileName']
        stored.update(payload)
        if any(stored[key]!=current[key] for key in payload):
            con.execute('UPDATE ai_discovery_configs SET data=?,version=version+1,updated_at=? WHERE site_id=?',(dump(stored),now(),site_id))
            con.execute('UPDATE ai_discovery_states SET next_check=0 WHERE site_id=?',(site_id,))
    return ensure_config(site_id)


def set_key_file_name(site_id,filename):
    """Operator-only adoption of an ALREADY public, exact known ikas key FILE.

    No public API exposes this operation, and no remote file is written. The
    normal check/enable sequence must obtain a fresh proof at the new location.
    """
    ensure_config(site_id)
    with db() as con:site,current=_snapshot(con,site_id)
    if site.get('connectionType')!='ikas':raise ValueError('Alternatif kök anahtar dosyası yalnız İkas projesinde kullanılabilir.')
    desired={**current,'keyFileName':filename}
    desired['keyLocation']=current['origin']+'/'+_key_file_name(desired)
    try:verified=_verify_key(site,desired)
    except (network.NetworkError,ValueError):verified=False
    if not verified:raise ValueError('Alternatif anahtar dosyası canlıda HTTP 200 ve tam anahtar gövdesiyle doğrulanamadı; ayarlar değiştirilmedi.')
    with db() as con:
        con.execute('BEGIN IMMEDIATE');_current(con,site,current)
        if _site(con,site_id).get('connectionType')!='ikas':raise ValueError('İkas bağlantı türü doğrulama sırasında değişti; ayarlar değiştirilmedi.')
        if _key_file_name(current)==filename:return current
        stored={key:value for key,value in current.items() if key not in ('version','keyLocation')}
        stored.update(keyFileName=filename,indexNowEnabled=False)
        con.execute('UPDATE ai_discovery_configs SET data=?,version=version+1,updated_at=? WHERE site_id=?',(dump(stored),now(),site_id))
        # Access/key caches belong to the previous path binding. Durable URL
        # receipts/batches are retained and other projects are never touched.
        con.execute("UPDATE ai_discovery_states SET data='{}',next_check=0,updated_at=? WHERE site_id=?",(now(),site_id))
    return ensure_config(site_id)


def _key_fresh(state,binding):
    try:
        observed=datetime.fromisoformat(state.get('keyVerifiedAt','')).timestamp()
    except (ValueError,TypeError):return False
    # ISO timestamps round to microseconds; tolerate only that sub-millisecond
    # serialization difference, not a future-dated or stale proof.
    return state.get('keyBinding')==binding and -0.001<=time.time()-observed<=KEY_PROOF_SECONDS


def _managed_public_path(site,parsed):
    """Narrow signed public-renderer exception; never the connector API itself."""
    proof=site.get('publicationConnection') or {};caps=proof.get('capabilities') or {}
    base=(proof.get('publicRoutes') or {}).get('baseUrl')
    if proof.get('verified') is not True or proof.get('verificationMode')!='signed_contract_and_public_hub' or any(caps.get(key) is not True for key in ('managedPages','publicDetail','publicHub')) or not isinstance(base,str):return False
    try:
        value=urlsplit(base)
        if _origin(base)!=_origin(site['url']) or value.query or value.fragment or value.username or value.password or parsed.query:return False
        prefix=value.path.rstrip('/')
        if not prefix or parsed.path!=prefix and not parsed.path.startswith(prefix+'/'):return False
        if any(part.casefold() in ('admin','administrator','api','includes','config','data','cron','inciadmin','biradmin') or part in ('.','..') or part.startswith('.') for part in prefix.split('/') if part):return False
        relative=parsed.path[len(prefix):].strip('/')
        return relative in ('','sitemap.xml') or bool(re.fullmatch(r'(?:blog|city|page)/[a-z0-9]+(?:-[a-z0-9]+)*',relative))
    except ValueError:return False


def _url(site,value):
    if not isinstance(value,str) or len(value)>2500 or any(ord(c)<33 or ord(c)==127 for c in value):return None
    try:
        parsed=urlsplit(value)
        if _origin(value)!=_origin(site['url']) or parsed.fragment or parsed.username or parsed.password:return None
        if re.search(r'%2f|%5c',parsed.path,re.I):return None
        decoded=unquote(parsed.path)
        if '%' in decoded or '@' in decoded or any(ord(char)<33 or ord(char)==127 for char in decoded) or '\\' in decoded:return None
        parts=decoded.split('/')
        private={'admin','administrator','inciadmin','biradmin','api','login','logout','account','checkout','cart','seo-connector','includes','config','data','cron','arama.php','search','hesabim','hesabım','hesap','sepet','odeme','ödeme','giris','giriş','uye','üye','kayit','kayıt'}
        managed=_managed_public_path(site,parsed)
        if any(((part.casefold() in private or part.casefold().endswith('.php') and part.casefold()[:-4] in private) and not (managed and part.casefold()=='seo-connector')) or part in ('.','..') or part.startswith('.') for part in parts if part):return None
        pairs=parse_qsl(parsed.query,keep_blank_values=True)
        if len(pairs)>4 or len({key for key,_ in pairs})!=len(pairs) or any(key not in ('id','slug','product_id','service_id') or not re.fullmatch(r'[A-Za-z0-9_-]{1,150}',item) for key,item in pairs):return None
        return urlunsplit(('https',parsed.netloc.lower(),parsed.path or '/',urlencode(sorted(pairs)),''))
    except (ValueError,TypeError):return None


def _indexable(item):
    meta=item.get('meta') if isinstance(item.get('meta'),dict) else {}
    status=meta.get('status',200)
    return item.get('active') is not False and item.get('noindex') is not True and not any(item.get(key) for key in ('passwordProtected','password_protected','requiresPassword','password')) and str(item.get('status') or '').casefold() not in ('retired','deleted','inactive','unpublished','draft','pending','scheduled','rejected','private','passwordprotected','password_protected') and not re.search(r'\b(?:noindex|none)\b',str(meta.get('robots') or ''),re.I) and type(status) is int and status==200


def _candidates(con,site):
    result={};explicitly_blocked=set()
    for row in con.execute('SELECT url,data FROM inventory WHERE site_id=?',(site['id'],)):
        item=json.loads(row['data']);url=_url(site,row['url']);meta=item.get('meta') or {}
        if url and (not _indexable(item) or (meta.get('canonical') and _url(site,meta['canonical'])!=url)):
            explicitly_blocked.add(url)
        if not url or not _indexable(item) or item.get('type') not in ('product','service','category','page','blog','city','geo'):continue
        # Inventory-derived URLs need the actual observed canonical. An API
        # listing without public head evidence is not silently called verified.
        if _url(site,meta.get('canonical'))!=url:continue
        fingerprint=_hash({key:item.get(key) for key in ('title','text','image','type')} | {'meta':{key:meta.get(key) for key in ('description','canonical','h1','robots','hasStructuredData')}})
        result[url]={'url':url,'hash':fingerprint,'source':'observed_inventory'}
    for row in con.execute("SELECT published_url,data FROM contents WHERE site_id=? AND status='published' AND published_url IS NOT NULL",(site['id'],)):
        item=json.loads(row['data']);url=_url(site,row['published_url'])
        if not url or url in explicitly_blocked or not _indexable(item):continue
        # The central publisher marks published only after public HTML proof.
        result[url]={'url':url,'hash':_hash({key:item.get(key) for key in ('title','html','excerpt','metaTitle','metaDescription','coverImage','type')}),'source':'verified_publication'}
    return result


def _http(url,method='GET',body=None,headers=None,*,timeout=6,max_bytes=1_000_000):
    """Pinned HTTPS, no redirects, bounded body; retain status/Retry-After only.

    The shared request helper raises on 4xx before exposing Retry-After. This
    narrow transport keeps that header so IndexNow backoff can be honored.
    """
    parsed,addresses=network.validate_url(url,require_https=True)
    if parsed.port not in (None,443):raise network.NetworkError('HTTPS portu desteklenmiyor.')
    connection=network.PinnedHTTPS(parsed.hostname,addresses[0],443,timeout)
    values={'User-Agent':network.USER_AGENT,'Accept-Encoding':'identity',**(headers or {})}
    values['Host']=parsed.hostname
    try:
        connection.request(method,(parsed.path or '/')+('?' + parsed.query if parsed.query else ''),body,values)
        response=connection.getresponse()
        # Error bodies are not evidence and may be arbitrarily large. Keep the
        # response status and Retry-After without storing or reading those bodies.
        raw=response.read(max_bytes+1) if response.status<400 else b''
        if len(raw)>max_bytes:raise network.NetworkError('Keşif yanıtı boyut sınırını aştı.')
        return {'status':response.status,'url':url,'headers':{key.lower():value for key,value in response.getheaders()},'body':raw}
    except (OSError,http.client.HTTPException):
        raise network.NetworkError('Keşif bağlantısı veya zaman aşımı hatası.') from None
    finally:connection.close()


def _public(url,**kwargs):
    return _http(url,**kwargs)


def _noindex(soup,headers,agent):
    applicable=[str(tag.get('content') or '') for tag in soup.find_all('meta') if str(tag.get('name','')).casefold() in ('robots',agent.casefold())]
    scope=None
    for part in headers.get('x-robots-tag','').split(','):
        match=re.match(r'\s*([a-z][a-z0-9_-]*):\s*(.*)',part,re.I)
        if match and match.group(1).casefold() not in ('max-snippet','max-image-preview','max-video-preview','unavailable_after'):
            scope=match.group(1).casefold();part=match.group(2)
        if scope is None or scope==agent.casefold():applicable.append(part)
    return bool(re.search(r'\b(?:noindex|none)\b',' '.join(applicable),re.I))


class _RobotsPolicy:
    """Specific UA groups, merged equal groups and longest matching path rule.

    Kept independent of Python's version-dependent urllib.robotparser first-rule
    behavior. Wildcards/$ and percent-encoded unreserved octets follow RFC9309;
    this audit remains a UA simulation, not a search engine access guarantee.
    """
    def __init__(self,text):
        self.groups=[];agents=[];rules=[];seen_rules=False
        for line in text.splitlines():
            line=line.split('#',1)[0].strip()
            if ':' not in line:continue
            key,value=line.split(':',1);key=key.strip().casefold();value=value.strip()
            if key=='user-agent':
                if seen_rules:
                    self.groups.append((agents,rules));agents=[];rules=[];seen_rules=False
                if value:agents.append(value.split('/')[0].casefold())
            elif key in ('allow','disallow') and agents:
                seen_rules=True
                if value:rules.append((value,key=='allow'))
        if agents:self.groups.append((agents,rules))

    @staticmethod
    def _normal(value,rule=False):
        value=quote(value,safe='/?=&%'+('*' if rule else ''))
        def octet(match):
            char=chr(int(match.group(1),16))
            return char if re.fullmatch(r'[A-Za-z0-9._~-]',char) else '%'+match.group(1).upper()
        return re.sub(r'%([0-9A-Fa-f]{2})',octet,value)

    def can_fetch(self,agent,url):
        agent=agent.casefold();selected=[];specificity=-1
        for agents,rules in self.groups:
            matches=[len(value) for value in agents if value!='*' and value in agent]
            score=max(matches) if matches else 0 if '*' in agents else -1
            if score>specificity:specificity=score;selected=list(rules)
            elif score==specificity and score>=0:selected.extend(rules)
        parsed=urlsplit(url);target=self._normal((parsed.path or '/')+('?' + parsed.query if parsed.query else ''))
        matched=[]
        for raw,allowed in selected:
            exact=raw.endswith('$');pattern=self._normal(raw[:-1] if exact else raw,rule=True)
            # fnmatch's optimized wildcard matcher avoids exponential regex
            # backtracking; '?' is literal in robots path rules.
            glob=pattern.replace('?','[?]')+('' if exact else '*')
            if fnmatch.fnmatchcase(target,glob):
                length=len(re.findall(r'%[0-9A-F]{2}|.',pattern.replace('*','')))
                matched.append((length,allowed))
        return max(matched)[1] if matched else True


def _access(site,sample_url):
    origin=_origin(site['url']);stamp=now();robots_url=origin+'/robots.txt';parser=None;allowed_default=None
    robots={'url':robots_url,'state':'unavailable','status':None,'fetchedAt':stamp,'sitemapUrls':[]}
    try:
        response=_public(robots_url,max_bytes=512_000)
        robots['status']=response['status']
        if response['status']==404:
            robots['state']='missing';allowed_default=True
        elif response['status']==200:
            text=response['body'].decode('utf-8-sig',errors='strict')
            if 'text/html' not in response['headers'].get('content-type','').lower() and not re.search(r'<(?:html|!doctype)',text,re.I):
                parser=_RobotsPolicy(text);robots['state']='observed'
                robots['sitemapUrls']=list(dict.fromkeys(url for line in text.splitlines() if line.strip().lower().startswith('sitemap:') and (url:=_url(site,line.partition(':')[2].strip()))))[:5]
    except (network.NetworkError,UnicodeError,ValueError):pass
    probes=[]
    for agent in AGENTS:
        allowed=parser.can_fetch(agent,sample_url) if parser else allowed_default
        probe={'agent':agent,'label':agent,'userAgent':agent,'state':'unavailable','httpStatus':None,'robotsAllowed':allowed,'canonicalMatches':None,'indexable':None,'note':'Merkezimizin User-Agent denemesi; gerçek bot ziyareti değildir.'}
        try:
            response=_public(sample_url,headers={'User-Agent':agent},timeout=5)
            probe['httpStatus']=response['status']
            if response['status']==200 and 'text/html' in response['headers'].get('content-type','').lower():
                soup=BeautifulSoup(response['body'].decode('utf-8-sig',errors='strict'),'html.parser')
                canonical=soup.find_all('link',rel='canonical')
                matches=len(canonical)==1 and _url(site,canonical[0].get('href'))==sample_url
                noindex=_noindex(soup,response['headers'],agent)
                probe.update(state='blocked' if allowed is False or noindex else 'observed',canonicalMatches=matches,noindex=noindex,indexable=(bool(matches and not noindex and allowed) if allowed is not None else None))
            else:probe['state']='blocked' if response['status'] in (401,403) or allowed is False else 'unavailable'
        except (network.NetworkError,ValueError,UnicodeError):pass
        probes.append(probe)
    sitemap_url=next(iter(robots['sitemapUrls']),origin+'/sitemap.xml')
    sitemap={'state':'unavailable','url':sitemap_url,'httpStatus':None,'checkedAt':stamp,'entries':None,'containsSample':None}
    try:
        response=_public(sitemap_url,max_bytes=1_000_000,timeout=6)
        sitemap['httpStatus']=response['status']
        if response['status']==200 and not re.search(br'<!DOCTYPE|<!ENTITY',response['body'],re.I):
            root=ET.fromstring(response['body'])
            if root.tag.split('}')[-1] in ('urlset','sitemapindex'):
                urls=[node.text for node in root.iter() if node.tag.split('}')[-1]=='loc'][:5000]
                sitemap.update(state='observed',entries=len(urls),containsSample=sample_url in urls)
    except (network.NetworkError,ValueError,ET.ParseError):pass
    return {'state':'observed' if all(item['state']=='observed' and item['robotsAllowed'] is not None for item in probes) else 'partial','checkedAt':stamp,'sampleUrl':sample_url,'robots':robots,'sitemap':sitemap,'probes':probes,'_robotsPolicy':(parser,allowed_default)}


def _verify_key(site,config):
    response=_public(config['keyLocation'],max_bytes=256,timeout=6)
    return response['status']==200 and response['url']==config['keyLocation'] and response['body']==config['key'].encode() and 'text/html' not in response['headers'].get('content-type','').lower()


def _retry_after(value,stamp):
    try:
        seconds=int(value)
        return stamp+max(0,seconds)
    except (ValueError,TypeError,OverflowError):
        try:return max(stamp,parsedate_to_datetime(value).timestamp())
        except (ValueError,TypeError,OverflowError):return stamp


def _day(site):
    return datetime.fromtimestamp(time.time(),ZoneInfo(site.get('timezone','Europe/Istanbul'))).date().isoformat()


def _submit(site,config,state,token,robots_policy):
    binding=_binding(site,config);stamp=time.time();day=_day(site)
    with db() as con:
        con.execute('BEGIN IMMEDIATE');_current(con,site,config)
        owned=con.execute('SELECT lease_token FROM ai_discovery_states WHERE site_id=?',(site['id'],)).fetchone()
        if not owned or owned['lease_token']!=token:raise ValueError('Keşif görevinin kilidi değişti.')
        candidates=_candidates(con,site)
        all_candidates=dict(candidates)
        parser,allowed_default=robots_policy
        if parser is None and allowed_default is None:return {'state':'unavailable','nextRetryAt':stamp+3600}
        candidates={url:item for url,item in candidates.items() if (parser.can_fetch('bingbot',url) if parser else allowed_default) is True}
        access=state.get('access') or {}
        bing=next((probe for probe in access.get('probes',[]) if probe['agent']=='bingbot'),{})
        if bing.get('httpStatus') in (401,403,404,410) or bing.get('canonicalMatches') is False or bing.get('noindex') is True:
            candidates.pop(access.get('sampleUrl'),None)
        blocked=[_hash([url,item['hash']]) for url,item in all_candidates.items() if url not in candidates]
        state['candidateAudit']={'checkedAt':now(),'knownCount':len(all_candidates),'eligibleCount':len(candidates),'blockedCount':len(blocked),'blockedFingerprints':blocked[:2000]}
        known={row['url']:dict(row) for row in con.execute('SELECT * FROM ai_discovery_urls WHERE site_id=? AND binding=?',(site['id'],binding))}
        pending=[value for url,value in sorted(candidates.items()) if not known.get(url) or known[url]['content_hash']!=value['hash']]
        daily=con.execute('SELECT url_count FROM ai_discovery_daily WHERE site_id=? AND day=?',(site['id'],day)).fetchone()
        remaining=MAX_DAILY_URLS-(daily['url_count'] if daily else 0)
        if remaining<=0:return {'state':'daily_limit','nextRetryAt':stamp+3600}
        batch=con.execute("SELECT * FROM ai_discovery_batches WHERE site_id=? AND binding=? AND status IN ('retry_wait','submitting','waiting_key') ORDER BY created_at LIMIT 1",(site['id'],binding)).fetchone()
        if batch:
            batch=dict(batch);data=json.loads(batch['data'])
            if batch['due_at']>stamp:return {'state':'waiting_key' if batch['status']=='waiting_key' else 'retry_wait','nextRetryAt':batch['due_at']}
            items=data['items']
            if any(item['url'] not in candidates or candidates[item['url']]['hash']!=item['hash'] for item in items):
                con.execute("UPDATE ai_discovery_batches SET status='superseded',updated_at=? WHERE id=?",(now(),batch['id']))
                return {'state':'ready','nextRetryAt':stamp+60}
        else:
            items=pending[:min(MAX_BATCH,remaining)]
            if not items:return {'state':('unavailable' if blocked else state.get('indexNowState','ready') if state.get('indexNowState') in ('accepted','key_validation_pending') else 'ready'),'nextRetryAt':stamp+3600 if blocked else None}
            batch_hash=_hash([[item['url'],item['hash']] for item in items])
            existing=con.execute('SELECT * FROM ai_discovery_batches WHERE site_id=? AND binding=? AND batch_hash=?',(site['id'],binding,batch_hash)).fetchone()
            if existing:
                if existing['status'] not in ('accepted','key_validation_pending','superseded'):
                    return {'state':'unavailable' if existing['status']=='rejected' else existing['status'],'nextRetryAt':existing['due_at'] or None}
                # A→B→A is a new transition even though A's hash existed in an
                # older receipt. Current URL-ledger comparison above proves it
                # needs notifying again; a repeated unchanged A never gets here.
                batch=dict(existing);data=json.loads(batch['data']);data['items']=items
            else:
                identifier=uuid.uuid4().hex;data={'items':items,'attemptDay':day,'attemptsToday':0}
                con.execute("INSERT INTO ai_discovery_batches VALUES(?,?,?,?,'prepared',?,0,0,?,?)",(identifier,site['id'],binding,batch_hash,dump(data),now(),now()))
                batch={'id':identifier,'attempts':0}
        if len(items)>remaining:return {'state':'daily_limit','nextRetryAt':stamp+3600}
        attempts_today=data.get('attemptsToday',0) if data.get('attemptDay')==day else 0
        if attempts_today>=MAX_ATTEMPTS_PER_DAY:return {'state':'retry_wait','nextRetryAt':stamp+3600}
        data.update(attemptDay=day,attemptsToday=attempts_today+1)
        # Persist both intent and traffic budget before making a request. An
        # uncertain response is safely retried as a bounded URL notification.
        con.execute("UPDATE ai_discovery_batches SET status='submitting',data=?,attempts=attempts+1,due_at=?,updated_at=? WHERE id=?",(dump(data),stamp+300,now(),batch['id']))
        con.execute('INSERT INTO ai_discovery_daily VALUES(?,?,?,1) ON CONFLICT(site_id,day) DO UPDATE SET url_count=url_count+excluded.url_count,batch_count=batch_count+1',(site['id'],day,len(items)))
    payload={'host':urlsplit(config['origin']).hostname,'key':config['key'],'keyLocation':config['keyLocation'],'urlList':[item['url'] for item in items]}
    status=None;retry_at=0
    try:
        response=_http(ENDPOINT,'POST',dump(payload).encode(),{'Content-Type':'application/json; charset=utf-8','Accept':'application/json'},timeout=12,max_bytes=8192)
        status=response['status']
        if status in (200,202):outcome='accepted' if status==200 else 'key_validation_pending'
        elif status==403:outcome='waiting_key';retry_at=stamp+86400
        elif status==429 or 500<=status<600:
            outcome='retry_wait';retry_at=max(stamp+min(3600,60*2**min(batch['attempts'],5)),_retry_after(response['headers'].get('retry-after'),stamp))
        else:outcome='rejected'
    except network.NetworkError:
        outcome='retry_wait';retry_at=stamp+min(3600,60*2**min(batch['attempts'],5))
    with db() as con:
        con.execute('BEGIN IMMEDIATE');_current(con,site,config)
        lease=con.execute('SELECT lease_token,lease_until FROM ai_discovery_states WHERE site_id=?',(site['id'],)).fetchone()
        if not lease or lease['lease_token']!=token or lease['lease_until']<=time.time():
            raise ValueError('Bildirim yanıtında görev kilidi değişti; başka görevin sonucuna yazılmadı.')
        data.update(httpStatus=status,urlCount=len(items),lastAttemptAt=now())
        if status==200:data['acceptedCount']=data.get('acceptedCount',0)+1
        con.execute('UPDATE ai_discovery_batches SET status=?,data=?,due_at=?,updated_at=? WHERE id=? AND site_id=?',(outcome,dump(data),retry_at,now(),batch['id'],site['id']))
        if status in (200,202):
            for item in items:
                con.execute('INSERT INTO ai_discovery_urls VALUES(?,?,?,?,?,?,?) ON CONFLICT(site_id,url) DO UPDATE SET binding=excluded.binding,content_hash=excluded.content_hash,state=excluded.state,http_status=excluded.http_status,last_submitted_at=excluded.last_submitted_at',(site['id'],item['url'],binding,item['hash'],outcome,status,now()))
    return {'state':outcome if outcome!='rejected' else 'unavailable','lastHttpStatus':status,'nextRetryAt':retry_at or None,'lastAcceptedAt':now() if status==200 else state.get('lastAcceptedAt'),'keyRejected':status==403}


def run_for_site(site_id):
    ensure_config(site_id);token=secrets.token_hex(16)
    with db() as con:
        con.execute('BEGIN IMMEDIATE');site,config=_snapshot(con,site_id)
        row=con.execute('SELECT * FROM ai_discovery_states WHERE site_id=?',(site_id,)).fetchone()
        if not config['enabled']:return {'state':'disabled'}
        if row['lease_until']>time.time():return {'state':'running'}
        state=json.loads(row['data'])
        con.execute('UPDATE ai_discovery_states SET lease_token=?,lease_until=? WHERE site_id=?',(token,time.time()+180,site_id))
        candidates=_candidates(con,site)
    try:
        sample=next((item['url'] for item in candidates.values() if item['source']=='verified_publication'),next(iter(candidates),config['origin']+'/'))
        state['access']=_access(site,sample)
        robots_policy=state['access'].pop('_robotsPolicy')
        state['accessBinding']=_binding(site,config)
        try:verified=_verify_key(site,config)
        except (network.NetworkError,ValueError):verified=False
        state.update(lastCheckAt=now(),keyVerifiedAt=now() if verified else None,keyBinding=_binding(site,config) if verified else None)
        if not config['indexNowEnabled']:outcome={'state':'disabled','nextRetryAt':None}
        elif not verified:outcome={'state':'waiting_key','nextRetryAt':None}
        else:outcome=_submit(site,config,state,token,robots_policy)
        if outcome.pop('keyRejected',False):state.update(keyVerifiedAt=None,keyBinding=None)
        state.update({key:value for key,value in outcome.items() if key!='state'},indexNowState=outcome['state'],lastRunAt=now())
        with db() as con:
            con.execute('BEGIN IMMEDIATE');_current(con,site,config)
            con.execute('UPDATE ai_discovery_states SET data=?,next_check=?,updated_at=? WHERE site_id=? AND lease_token=?',(dump(state),time.time()+CHECK_INTERVAL,now(),site_id,token))
        return {'state':outcome['state'],'checkedAt':state['lastCheckAt']}
    finally:
        with db() as con:con.execute('UPDATE ai_discovery_states SET lease_token=NULL,lease_until=0 WHERE site_id=? AND lease_token=?',(site_id,token))


def queue_check(site_id,*,force=False):
    ensure_config(site_id)
    with db() as con:
        con.execute('BEGIN IMMEDIATE');site,config=_snapshot(con,site_id)
        if not config['enabled']:return {'queued':False,'jobId':None,'state':'disabled','nextCheckAt':None}
        if not force and not site.get('autopilot'):return {'queued':False,'jobId':None,'state':'disabled','nextCheckAt':None}
        state=con.execute('SELECT next_check FROM ai_discovery_states WHERE site_id=?',(site_id,)).fetchone()
        reference='ai-discovery-'+site_id
        existing=con.execute("SELECT id,status FROM jobs WHERE kind='ai_discovery' AND ref_id=?",(reference,)).fetchone()
        if existing and existing['status'] in ('queued','running'):return {'queued':False,'jobId':existing['id'],'state':existing['status'],'nextCheckAt':state['next_check']}
        if not force and state['next_check']>time.time():return {'queued':False,'jobId':None,'state':'retry_wait','nextCheckAt':state['next_check']}
        identifier=existing['id'] if existing else uuid.uuid4().hex
        con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,attempts,due_at,created_at) VALUES(?,?,'ai_discovery',?,'queued',0,?,?) ON CONFLICT(kind,ref_id) DO UPDATE SET status='queued',attempts=0,due_at=excluded.due_at,last_error=NULL",(identifier,site_id,reference,time.time(),now()))
        return {'queued':True,'jobId':identifier,'state':'queued','nextCheckAt':time.time()}


def queue_due(site_id):
    return queue_check(site_id)


def execute_job(site_id,reference):
    if reference!='ai-discovery-'+site_id:raise ValueError('Keşif işi bu projeye ait değil.')
    return run_for_site(site_id)


def report(site_id):
    config=ensure_config(site_id)
    with db() as con:
        site,current=_snapshot(con,site_id)
        row=con.execute('SELECT * FROM ai_discovery_states WHERE site_id=?',(site_id,)).fetchone();state=json.loads(row['data'])
        binding=_binding(site,current);candidates=_candidates(con,site)
        known={value['url']:dict(value) for value in con.execute('SELECT * FROM ai_discovery_urls WHERE site_id=? AND binding=?',(site_id,binding))}
        pending=sum(not known.get(url) or known[url]['content_hash']!=item['hash'] for url,item in candidates.items())
        batches=[dict(value) for value in con.execute('SELECT * FROM ai_discovery_batches WHERE site_id=? AND binding=? ORDER BY updated_at DESC LIMIT 10',(site_id,binding))]
        accepted_batches=sum(json.loads(value['data']).get('acceptedCount',1 if value['status']=='accepted' else 0) for value in con.execute('SELECT data,status FROM ai_discovery_batches WHERE site_id=? AND binding=?',(site_id,binding)))
        job=con.execute("SELECT id,status FROM jobs WHERE site_id=? AND kind='ai_discovery' AND ref_id=?",(site_id,'ai-discovery-'+site_id)).fetchone()
    effective=state.get('indexNowState','ready' if _key_fresh(state,binding) else 'waiting_key') if current['enabled'] and current['indexNowEnabled'] else 'disabled'
    if current['indexNowEnabled'] and not _key_fresh(state,binding):effective='waiting_key'
    recent=[]
    for batch in batches:
        data=json.loads(batch['data']);recent.append({'at':batch['updated_at'],'state':batch['status'],'urlCount':data.get('urlCount',len(data.get('items',[]))),'httpStatus':data.get('httpStatus'),'retryAt':batch['due_at'] or None})
    access=state.get('access') if state.get('accessBinding')==binding else None
    if not access:access={'state':'not_checked','checkedAt':None,'sampleUrl':None,'robots':{'state':'unavailable','status':None,'url':current['origin']+'/robots.txt','fetchedAt':None,'sitemapUrls':[]},'probes':[{'agent':agent,'label':agent,'userAgent':agent,'state':'unavailable','httpStatus':None,'robotsAllowed':None,'canonicalMatches':None,'indexable':None,'note':'Henüz User-Agent kontrolü yapılmadı.'} for agent in AGENTS]}
    return {'siteId':site_id,'config':{key:config[key] for key in ('enabled','indexNowEnabled','key','keyLocation','version')},'job':{'state':job['status'] if job else 'idle','jobId':job['id'] if job else None,'nextCheckAt':row['next_check'] or None,'lastRunAt':state.get('lastRunAt')},'indexNow':{'state':effective,'keyVerifiedAt':state.get('keyVerifiedAt') if state.get('keyBinding')==binding else None,'lastCheckAt':state.get('lastCheckAt'),'lastAcceptedAt':state.get('lastAcceptedAt'),'pendingCount':pending,'eligibleUrlCount':len(candidates),'acceptedUrlCount':sum(value['http_status']==200 for value in known.values()),'keyValidationPendingUrlCount':sum(value['http_status']==202 for value in known.values()),'acceptedBatchCount':accepted_batches,'lastHttpStatus':state.get('lastHttpStatus'),'nextRetryAt':state.get('nextRetryAt'),'acceptedDoesNotMeanIndexed':True},'access':access,'recent':recent,'limitations':LIMITATIONS,'documentation':[{'title':'IndexNow documentation','url':'https://www.indexnow.org/documentation'},{'title':'IndexNow FAQ','url':'https://www.indexnow.org/faq'}]}
