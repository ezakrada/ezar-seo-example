"""Project-only browser readership and actual Google Search Console history.

Browser counters are estimates, not audited unique people or guaranteed reads.
No IP address, raw user agent, cookies or visitor identity is retained. Google
positions are impression-weighted reported averages, never AI/SERP guesses.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from html import escape
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode, urljoin
from zoneinfo import ZoneInfo

from .db import db, dump, now
from .security import decrypt, encrypt
from .performance_client import TRACKER_JS  # noqa: F401  (performance_router için dışa aktarılır)

DEFAULT_CONFIG = {"enabled":True,"retentionDays":90,"rankPeriodDays":7}
MAX_SESSION_SECONDS = 1800
MAX_EVENTS_PER_MINUTE = 1200
# Tek bir istemcinin sitenin dakikalık ölçüm kotasını tüketmesini önler.
MAX_EVENTS_PER_CLIENT_PER_MINUTE = 120
MAX_SESSIONS_PER_DAY = 20000
MAX_HISTORY_ROWS = 2000
MAX_CLICKS_PER_SESSION = 40
TARGET_QUERY_KEYS = {"id","slug","product_id","service_id"}
SOURCE = "google_search_console_api"
BOT = re.compile(r"bot|crawler|spider|slurp|headless|preview|facebookexternalhit|lighthouse|pagespeed|curl|wget|python|httpclient|selenium|playwright|puppeteer|monitor|uptime",re.I)
READ_LIMITATIONS = [
    "Görüntüleme aynı yazı ve 30 dakikalık rastgele tarayıcı oturumu için bir kez sayılır; benzersiz insan sayısı değildir.",
    "Etkileşimli okuma, görünür sayfada en az 30 etkin saniye ve yüzde 50 kaydırma bildirimidir; içeriğin anlaşıldığını kanıtlamaz.",
    "Bilinen botlar süzülür. JavaScript engelleyicileri, gizlilik tercihleri ve sahte istemci bildirimleri ölçümü etkileyebilir.",
    "IP, ham kullanıcı aracısı ve ziyaretçi kimliği saklanmaz. Günlük toplamlar UTC günlerine göredir; geçmiş kurulum öncesine doldurulmaz.",
]
RANK_LIMITATIONS = [
    "Konum Google Search Console'un gösterimlere göre ortalama konumudur; anlık sabit arama sırası değildir.",
    "Google API üst satırları döndürür; bütün sorguları veya anonimleştirilmiş sorguları garanti etmez. Sorgu/sayfa toplamları mülk toplamına eşit olmayabilir.",
    "Yalnızca aynı kaynak, mülk, sorgu, URL, ülke ve cihazın eşit uzunlukta, çakışmayan kesinleşmiş tarih dönemleri karşılaştırılır.",
    "Eksik satır sıfır gösterim veya kayıp sıra olarak yorumlanmaz. Bir değişim SEO işlemlerinin tek başına neden olduğunu kanıtlamaz.",
]
CLICK_LIMITATIONS = [
    "Tıklamalar yalnız bu yazıdan bilinen site içi sayfalara gönderilen tarayıcı sinyalleridir; satış, müşteri adayı veya Google arama tıklaması değildir.",
    "Tıklama oranı, en az bir bağlantıya tıklayan anonim yazı oturumlarının v2 ile ölçülebilen yazı oturumlarına oranıdır; benzersiz kişi sayısı değildir.",
    "Eski istemci dönemindeki tıklamalar bilinmez. Sıfır yalnız v2 sinyali gözlendikten sonraki ölçülen oturumlar içindir; geçmişe tıklama eklenmez.",
    "Günlük tıklamalar ilk kabul edilen v2 oturum sinyalinin UTC gününe bağlanır; bir oturum birden fazla hedefe tıklasa da toplamda bir tıklayan oturum sayılır.",
    "İstemci bildirimi bağımsız ziyaretçi denetimi değildir. Bilinen botlar, tekrarlar ve oturum sınırları süzülür; IP ve ziyaretçi kimliği saklanmaz.",
]


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS performance_config(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL,secret TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS performance_sessions(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,session_hash TEXT NOT NULL,period INTEGER NOT NULL,active_seconds INTEGER NOT NULL DEFAULT 0,scroll_percent INTEGER NOT NULL DEFAULT 0,engaged INTEGER NOT NULL DEFAULT 0,started_at TEXT NOT NULL,last_event_at TEXT NOT NULL,PRIMARY KEY(site_id,url,session_hash,period));
        CREATE INDEX IF NOT EXISTS performance_sessions_age ON performance_sessions(last_event_at);
        CREATE TABLE IF NOT EXISTS performance_daily(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,day TEXT NOT NULL,views INTEGER NOT NULL DEFAULT 0,engaged_reads INTEGER NOT NULL DEFAULT 0,active_seconds INTEGER NOT NULL DEFAULT 0,first_at TEXT NOT NULL,last_at TEXT NOT NULL,PRIMARY KEY(site_id,url,day));
        CREATE TABLE IF NOT EXISTS performance_installations(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,first_event_at TEXT NOT NULL,last_event_at TEXT NOT NULL,PRIMARY KEY(site_id,url));
        CREATE TABLE IF NOT EXISTS performance_limits(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,bucket INTEGER NOT NULL,event_count INTEGER NOT NULL,PRIMARY KEY(site_id,bucket));
        CREATE TABLE IF NOT EXISTS performance_client_limits(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,client_hash TEXT NOT NULL,bucket INTEGER NOT NULL,event_count INTEGER NOT NULL,PRIMARY KEY(site_id,client_hash,bucket));
        CREATE TABLE IF NOT EXISTS performance_queries(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,query TEXT NOT NULL,country TEXT NOT NULL,device TEXT NOT NULL,created_at TEXT NOT NULL,UNIQUE(site_id,query,country,device));
        CREATE TABLE IF NOT EXISTS performance_sc_history(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,binding TEXT NOT NULL,period_key TEXT NOT NULL,data TEXT NOT NULL,synced_at TEXT NOT NULL,UNIQUE(site_id,binding,period_key));
        CREATE INDEX IF NOT EXISTS performance_sc_site ON performance_sc_history(site_id,synced_at DESC);
        CREATE TABLE IF NOT EXISTS performance_rank_daily(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,local_date TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(site_id,local_date));
        CREATE TABLE IF NOT EXISTS performance_click_installations(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,first_event_at TEXT NOT NULL,last_event_at TEXT NOT NULL,PRIMARY KEY(site_id,url));
        CREATE TABLE IF NOT EXISTS performance_click_daily(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,day TEXT NOT NULL,eligible_views INTEGER NOT NULL DEFAULT 0,link_clicks INTEGER NOT NULL DEFAULT 0,clicking_sessions INTEGER NOT NULL DEFAULT 0,scroll_sum INTEGER NOT NULL DEFAULT 0,first_at TEXT NOT NULL,last_at TEXT NOT NULL,PRIMARY KEY(site_id,url,day));
        CREATE TABLE IF NOT EXISTS performance_link_daily(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,target_url TEXT NOT NULL,day TEXT NOT NULL,title TEXT NOT NULL,kind TEXT NOT NULL,clicks INTEGER NOT NULL DEFAULT 0,clicking_sessions INTEGER NOT NULL DEFAULT 0,last_at TEXT NOT NULL,PRIMARY KEY(site_id,url,target_url,day));
        CREATE TABLE IF NOT EXISTS performance_click_events(site_id TEXT NOT NULL,url TEXT NOT NULL,session_hash TEXT NOT NULL,period INTEGER NOT NULL,event_id TEXT NOT NULL,target_url TEXT NOT NULL,created_at TEXT NOT NULL,PRIMARY KEY(site_id,url,session_hash,period,event_id),FOREIGN KEY(site_id,url,session_hash,period) REFERENCES performance_sessions(site_id,url,session_hash,period) ON DELETE CASCADE);
        CREATE INDEX IF NOT EXISTS performance_click_events_age ON performance_click_events(created_at);
        """)
        columns={row["name"] for row in con.execute("PRAGMA table_info(performance_sessions)")}
        for name,definition in (("tracker_version","INTEGER NOT NULL DEFAULT 1"),("cohort_day","TEXT"),("click_count","INTEGER NOT NULL DEFAULT 0"),("clicked","INTEGER NOT NULL DEFAULT 0")):
            if name not in columns:con.execute("ALTER TABLE performance_sessions ADD COLUMN "+name+" "+definition)


def _site(con,site_id):
    row=con.execute("SELECT id,data FROM sites WHERE id=?",(site_id,)).fetchone()
    if not row:raise ValueError("Proje bulunamadı.")
    return {**json.loads(row["data"]),"id":site_id}


def _config(con,site_id):
    row=con.execute("SELECT * FROM performance_config WHERE site_id=?",(site_id,)).fetchone()
    return {**DEFAULT_CONFIG,**(json.loads(row["data"]) if row else {})},row


def get_config(site_id):
    init_schema()
    with db() as con:
        _site(con,site_id)
        return _config(con,site_id)[0]


def configure(site_id,payload):
    if not isinstance(payload,dict) or set(payload)-set(DEFAULT_CONFIG):raise ValueError("Ölçüm ayarı geçersiz.")
    for key,value in payload.items():
        if (key=="enabled" and type(value) is not bool) or (key=="retentionDays" and (type(value) is not int or value not in (30,90,180,365))) or (key=="rankPeriodDays" and (type(value) is not int or value not in (7,28))):
            raise ValueError("Ölçüm ayarı değeri geçersiz.")
    ensure_tracking_key(site_id)
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        config,row=_config(con,site_id)
        config.update(payload)
        con.execute("UPDATE performance_config SET data=?,updated_at=? WHERE site_id=?",(dump(config),now(),site_id))
    return config


def ensure_tracking_key(site_id):
    """Private deployment helper. Never return this key from a browser API."""
    init_schema()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        _site(con,site_id)
        config,row=_config(con,site_id)
        if row:return decrypt(row["secret"])
        key=secrets.token_urlsafe(32)
        stamp=now()
        con.execute("INSERT INTO performance_config VALUES(?,?,?,?,?)",(site_id,dump(config),encrypt(key),stamp,stamp))
        return key


def _url(value):
    from .engine import canonical_url
    if not isinstance(value,str) or len(value)>2500 or any(ord(c)<32 for c in value):raise ValueError("Yazı adresi geçersiz.")
    parsed=urlsplit(value)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:raise ValueError("Ölçüm için HTTPS yazı adresi gerekir.")
    return canonical_url(value)


def _origin(url):
    parsed=urlsplit(url)
    return urlunsplit((parsed.scheme,parsed.netloc,"","",""))


def _own(site,url):
    try:
        base,target=urlsplit(site["url"]),urlsplit(url)
        return target.scheme==base.scheme=="https" and target.hostname==base.hostname and (target.port or 443)==(base.port or 443) and not target.username and not target.password and (target.path==base.path.rstrip("/") or target.path.startswith(base.path.rstrip("/")+"/"))
    except (ValueError,TypeError):return False


def tracking_token(key,site_id,url):
    return hmac.new(key.encode(),("ezar-performance-v1\n"+site_id+"\n"+_url(url)).encode(),hashlib.sha256).hexdigest()


def tracking_script(site_id,content_id,url,key,collector_base):
    """Pure renderer/PHP contract; the private signing key never enters HTML."""
    public_url=_url(url)
    base=_url(collector_base).rstrip("/")
    values={"src":base+"/public/performance/tracker.js","data-site":site_id,"data-content":str(content_id or ""),"data-url":public_url,"data-token":tracking_token(key,site_id,public_url)}
    return "<script defer "+" ".join(name+'="'+escape(value,quote=True)+'"' for name,value in values.items())+"></script>"


def tracking_snippet(site_or_id,content_id,url):
    site_id=site_or_id if isinstance(site_or_id,str) else site_or_id["id"]
    with db() as con:site=_site(con,site_id)
    if not _own(site,url):raise ValueError("Ölçüm betiği başka siteye yerleştirilemez.")
    base=os.getenv("SEO_ORIGIN","")
    if not base:raise ValueError("SEO_ORIGIN ölçüm adresi tanımlanmalıdır.")
    return tracking_script(site_id,content_id,url,ensure_tracking_key(site_id),base)


def _articles(con,site):
    result={}
    for row in con.execute("SELECT id,data,published_url,published_at FROM contents WHERE site_id=? AND status='published' AND published_url IS NOT NULL",(site["id"],)):
        try:url=_url(row["published_url"])
        except ValueError:continue
        if not _own(site,url):continue
        data=json.loads(row["data"])
        if not _indexable(data):continue
        result[url]={"url":url,"title":str(data.get("title",url))[:500],"contentId":row["id"],"publishedAt":row["published_at"],"source":"published_content"}
    for row in con.execute("SELECT id,data,url FROM inventory WHERE site_id=?",(site["id"],)):
        data=json.loads(row["data"])
        meta=data.get("meta") if isinstance(data.get("meta"),dict) else {}
        if data.get("type")!="blog" or data.get("active") is False or data.get("status") in ("draft","private","deleted","retired") or not _indexable(data):continue
        status=meta.get("status")
        if isinstance(status,int) and not 200<=status<400:continue
        try:url=_url(row["url"])
        except ValueError:continue
        if url in result or not _own(site,url):continue
        result[url]={"url":url,"title":str(data.get("title",url))[:500],"contentId":"inventory:"+row["id"],"publishedAt":None,"source":"observed_blog_inventory"}
    return result


def _indexable(item):
    meta=item.get("meta") if isinstance(item.get("meta"),dict) else {}
    return item.get("noindex") is not True and not re.search(r"\b(?:noindex|none)\b",str(meta.get("robots","")),re.I)


def _article(con,site,url):
    # A beacon reads the exact URL rows, never parses every product/body in a
    # large catalogue. The broader list is reserved for authenticated reports.
    row=con.execute("SELECT id,data FROM contents WHERE site_id=? AND status='published' AND published_url=? LIMIT 1",(site["id"],url)).fetchone()
    if row and _own(site,url):
        item=json.loads(row["data"])
        if not _indexable(item):return None
        return {"contentId":row["id"],"title":item.get("title",url),"html":item.get("html")}
    row=con.execute("SELECT id,data FROM inventory WHERE site_id=? AND url=?",(site["id"],url)).fetchone()
    if row:
        item=json.loads(row["data"]);meta=item.get("meta") if isinstance(item.get("meta"),dict) else {}
        status=meta.get("status")
        if item.get("type")=="blog" and item.get("active") is not False and item.get("status") not in ("draft","private","deleted","retired") and _indexable(item) and (not isinstance(status,int) or 200<=status<400) and _own(site,url):
            return {"contentId":"inventory:"+row["id"],"title":item.get("title",url),"html":item.get("html")}
    return None


def tracking_info(site_id):
    key=ensure_tracking_key(site_id)
    with db() as con:
        site=_site(con,site_id)
        articles=_articles(con,site)
        config,row=_config(con,site_id)
    base=os.getenv("SEO_ORIGIN","")
    entries=[{**item,"script":tracking_script(site_id,item["contentId"],item["url"],key,base)} for item in list(articles.values())[:200]] if base else []
    return {"siteId":site_id,"enabled":config["enabled"],"scriptUrl":base.rstrip("/")+"/public/performance/tracker.js" if base else None,"collectorUrl":base.rstrip("/")+"/public/performance/"+site_id+"/events" if base else None,"articles":entries,"articleCount":len(articles),"truncated":len(articles)>200,"instructions":"Her yazının gerçek sayfasına kendi script satırını ekleyin. Gizli anahtar tarayıcıya konmaz. İlk kabul edilen ziyaret kurulumun gözlendiğini gösterir.","limitations":READ_LIMITATIONS}


def _prune(con,site_id,retention):
    current=datetime.now(timezone.utc)
    con.execute("DELETE FROM performance_sessions WHERE site_id=? AND last_event_at<?",(site_id,(current-timedelta(days=2)).isoformat()))
    con.execute("DELETE FROM performance_limits WHERE site_id=? AND bucket<?",(site_id,int(time.time()//60)-120))
    con.execute("DELETE FROM performance_client_limits WHERE site_id=? AND bucket<?",(site_id,int(time.time()//60)-5))
    con.execute("DELETE FROM performance_daily WHERE site_id=? AND day<?",(site_id,(current.date()-timedelta(days=retention)).isoformat()))
    for table in ("performance_click_daily","performance_link_daily"):
        con.execute("DELETE FROM "+table+" WHERE site_id=? AND day<?",(site_id,(current.date()-timedelta(days=retention)).isoformat()))
    con.execute("DELETE FROM performance_sc_history WHERE site_id=? AND synced_at<?",(site_id,(current-timedelta(days=retention)).isoformat()))
    con.execute("DELETE FROM performance_sc_history WHERE site_id=? AND id NOT IN (SELECT id FROM performance_sc_history WHERE site_id=? ORDER BY synced_at DESC LIMIT 180)",(site_id,site_id))
    con.execute("DELETE FROM performance_rank_daily WHERE site_id=? AND local_date<?",(site_id,(current.date()-timedelta(days=retention)).isoformat()))


def maintenance(site_id=None):
    """Run periodically even for paused projects; no visit must extend retention."""
    init_schema()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        ids=[site_id] if site_id else [row["id"] for row in con.execute("SELECT id FROM sites")]
        for identifier in ids:
            config,_=_config(con,identifier)
            _prune(con,identifier,config["retentionDays"])
    return {"projects":len(ids)}


def _target_url(value):
    if not isinstance(value,str) or len(value)>1500:raise ValueError("Bağlantı hedefi geçersiz.")
    parsed=urlsplit(value)
    if parsed.fragment or parsed.username or parsed.password:raise ValueError("Bağlantı hedefi kişisel alan veya parça içeremez.")
    try:pairs=parse_qsl(parsed.query,keep_blank_values=True,strict_parsing=True)
    except ValueError:raise ValueError("Bağlantı kimliği geçersiz.") from None
    if len(pairs)>4 or len({key for key,_ in pairs})!=len(pairs) or any(key not in TARGET_QUERY_KEYS or not re.fullmatch(r"[A-Za-z0-9_-]{1,150}",item) for key,item in pairs):raise ValueError("Bağlantı yalnız bilinen sayfa kimliklerini içerebilir.")
    return _url(urlunsplit((parsed.scheme,parsed.netloc,parsed.path,urlencode(sorted(pairs)),"")))


def _target(con,site,value):
    url=_target_url(value)
    if not _own(site,url):raise ValueError("Bağlantı hedefi bu projeye ait değil.")
    row=con.execute("SELECT data FROM inventory WHERE site_id=? AND url=?",(site["id"],url)).fetchone()
    if not row:raise ValueError("Bağlantı hedefi bu projenin bilinen envanterinde değil.")
    item=json.loads(row["data"]);meta=item.get("meta") if isinstance(item.get("meta"),dict) else {}
    if item.get("active") is False or item.get("status") in ("draft","private","deleted","inactive","unpublished","retired") or not _indexable(item) or (type(meta.get("status")) is int and not 200<=meta["status"]<400):raise ValueError("Bağlantı hedefi şu anda doğrulanmış yayında değil.")
    kind=item.get("type")
    if kind not in ("product","service","page","category","collection","product_category","blog"):raise ValueError("Bu bağlantı türü ölçülmüyor.")
    return {"url":url,"title":str(item.get("title") or url)[:500],"kind":"category" if kind in ("collection","product_category") else kind}


def _click(con,site,article,url,digest,period,previous,payload,stamp):
    if not previous or previous["tracker_version"]!=2:return {"accepted":False,"state":"v2_view_required"}
    target=_target(con,site,payload["targetUrl"])
    if target["url"]==url:raise ValueError("Yazının kendi bağlantısı ürün/hizmet tıklaması değildir.")
    if isinstance(article.get("html"),str) and article["html"].strip():
        from bs4 import BeautifulSoup
        known=set()
        for anchor in BeautifulSoup(article["html"][:250000],"html.parser").find_all("a",href=True):
            try:known.add(_target_url(urljoin(url,anchor["href"])))
            except ValueError:continue
        if target["url"] not in known:raise ValueError("Bağlantı yayımlanan yazının gövdesinde bulunmuyor.")
    replay=con.execute("SELECT target_url FROM performance_click_events WHERE site_id=? AND url=? AND session_hash=? AND period=? AND event_id=?",(site["id"],url,digest,period,payload["eventId"])).fetchone()
    if replay:
        if replay["target_url"]!=target["url"]:raise ValueError("Aynı tıklama kimliği farklı hedef için kullanılamaz.")
        return {"accepted":True,"state":"recorded","duplicate":True}
    if previous["click_count"]>=MAX_CLICKS_PER_SESSION:return {"accepted":False,"state":"session_click_limit"}
    first_target=not con.execute("SELECT 1 FROM performance_click_events WHERE site_id=? AND url=? AND session_hash=? AND period=? AND target_url=? LIMIT 1",(site["id"],url,digest,period,target["url"])).fetchone()
    con.execute("INSERT INTO performance_click_events VALUES(?,?,?,?,?,?,?)",(site["id"],url,digest,period,payload["eventId"],target["url"],stamp))
    day=previous["cohort_day"]
    con.execute("UPDATE performance_click_daily SET link_clicks=link_clicks+1,clicking_sessions=clicking_sessions+?,last_at=? WHERE site_id=? AND url=? AND day=?",(int(not previous["clicked"]),stamp,site["id"],url,day))
    con.execute("INSERT INTO performance_link_daily VALUES(?,?,?,?,?,?,1,?,?) ON CONFLICT(site_id,url,target_url,day) DO UPDATE SET clicks=clicks+1,clicking_sessions=clicking_sessions+excluded.clicking_sessions,title=excluded.title,kind=excluded.kind,last_at=excluded.last_at",(site["id"],url,target["url"],day,target["title"],target["kind"],int(first_target),stamp))
    con.execute("UPDATE performance_sessions SET clicked=1,click_count=click_count+1,last_event_at=? WHERE site_id=? AND url=? AND session_hash=? AND period=?",(stamp,site["id"],url,digest,period))
    _prune(con,site["id"],_config(con,site["id"])[0]["retentionDays"])
    return {"accepted":True,"state":"recorded","duplicate":False}


def collect(site_id,payload,*,origin,user_agent,referer=None,client=None):
    """Limited public browser signal. Headers are checked, never persisted.

    ``client`` (istemci IP adresi) yalnızca dakikalık sınır için site anahtarıyla
    HMAC özetlenir; ham adres saklanmaz.
    """
    if not isinstance(payload,dict) or set(payload)-{"url","contentId","token","sessionId","event","activeSeconds","scrollPercent","trackerVersion","eventId","targetUrl"}:raise ValueError("Okuma bildirimi geçersiz.")
    public_url=_url(payload.get("url"))
    session=payload.get("sessionId")
    token=payload.get("token")
    event=payload.get("event")
    version=payload.get("trackerVersion",1)
    if type(version) is not int or version not in (1,2):raise ValueError("Ölçüm istemci sürümü geçersiz.")
    if not isinstance(session,str) or not re.fullmatch(r"[A-Za-z0-9_-]{22,80}",session) or not isinstance(token,str) or not re.fullmatch(r"[0-9a-f]{64}",token) or event not in ("view","read","click"):raise ValueError("Okuma kimliği geçersiz.")
    if event=="click":
        if version!=2 or not isinstance(payload.get("eventId"),str) or not re.fullmatch(r"[0-9a-f]{32}",payload["eventId"]):raise ValueError("Tıklama kimliği geçersiz.")
        _target_url(payload.get("targetUrl"))
    elif "eventId" in payload or "targetUrl" in payload:raise ValueError("Okuma bildirimi bağlantı verisi içeremez.")
    seconds,scroll=payload.get("activeSeconds",0),payload.get("scrollPercent",0)
    if type(seconds) is not int or not 0<=seconds<=MAX_SESSION_SECONDS or type(scroll) is not int or not 0<=scroll<=100:raise ValueError("Okuma süresi veya kaydırma geçersiz.")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        site=_site(con,site_id)
        config,row=_config(con,site_id)
        if not row or not config["enabled"]:return {"accepted":False,"state":"disabled"}
        if origin!=_origin(site["url"]) or not _own(site,public_url):raise ValueError("Ölçüm kaynağı bu projeyle eşleşmiyor.")
        key=decrypt(row["secret"])
        if not hmac.compare_digest(tracking_token(key,site_id,public_url),token):raise ValueError("Ölçüm imzası doğrulanamadı.")
        article=_article(con,site,public_url)
        if not article:raise ValueError("Ölçüm yalnızca bu projenin bilinen yayımlanmış yazısı için kabul edilir.")
        if payload.get("contentId") and payload["contentId"]!=article["contentId"]:raise ValueError("Yazı kimliği bu projeye ait değil.")
        if referer:
            try:
                # Browsers may send origin-only referrers to another origin.
                if _origin(referer)!=origin:raise ValueError
            except (ValueError,TypeError):raise ValueError("Ölçüm yönlendiren adresi doğrulanamadı.") from None
        if not user_agent or len(user_agent)>2000 or BOT.search(user_agent):return {"accepted":False,"state":"bot_filtered"}
        stamp=now();clock=time.time();bucket=int(clock//60);period=int(clock//MAX_SESSION_SECONDS)
        if client:
            client_hash=hmac.new(key.encode(),("client\n"+str(client)).encode(),hashlib.sha256).hexdigest()[:32]
            used=con.execute("SELECT event_count FROM performance_client_limits WHERE site_id=? AND client_hash=? AND bucket=?",(site_id,client_hash,bucket)).fetchone()
            if used and used["event_count"]>=MAX_EVENTS_PER_CLIENT_PER_MINUTE:return {"accepted":False,"state":"rate_limited"}
            con.execute("INSERT INTO performance_client_limits VALUES(?,?,?,1) ON CONFLICT(site_id,client_hash,bucket) DO UPDATE SET event_count=event_count+1",(site_id,client_hash,bucket))
        count=con.execute("SELECT event_count FROM performance_limits WHERE site_id=? AND bucket=?",(site_id,bucket)).fetchone()
        if count and count["event_count"]>=MAX_EVENTS_PER_MINUTE:return {"accepted":False,"state":"rate_limited"}
        con.execute("INSERT INTO performance_limits VALUES(?,?,1) ON CONFLICT(site_id,bucket) DO UPDATE SET event_count=event_count+1",(site_id,bucket))
        digest=hmac.new(key.encode(),("session\n"+str(period)+"\n"+session).encode(),hashlib.sha256).hexdigest()
        previous=None
        # Buckets only bound the lookup. A browser session's actual lifetime
        # starts at its accepted view, not at a global :00/:30 boundary. Keep
        # the original digest/row while that real 30-minute window is open.
        for candidate_period in (period,period-1):
            candidate_digest=hmac.new(key.encode(),("session\n"+str(candidate_period)+"\n"+session).encode(),hashlib.sha256).hexdigest()
            candidate=con.execute("SELECT * FROM performance_sessions WHERE site_id=? AND url=? AND session_hash=? AND period=?",(site_id,public_url,candidate_digest,candidate_period)).fetchone()
            if candidate:
                age=clock-datetime.fromisoformat(candidate["started_at"]).timestamp()
                if 0<=age<MAX_SESSION_SECONDS:
                    previous=candidate;digest=candidate_digest;period=candidate_period
                    break
        if not previous and event!="view":return {"accepted":False,"state":"view_required"}
        if event=="click":return _click(con,site,article,public_url,digest,period,previous,payload,stamp)
        day=datetime.now(timezone.utc).date().isoformat()
        if not previous:
            views=con.execute("SELECT coalesce(sum(views),0) FROM performance_daily WHERE site_id=? AND day=?",(site_id,day)).fetchone()[0]
            if views>=MAX_SESSIONS_PER_DAY:return {"accepted":False,"state":"daily_limit"}
            con.execute("INSERT INTO performance_sessions(site_id,url,session_hash,period,started_at,last_event_at) VALUES(?,?,?,?,?,?)",(site_id,public_url,digest,period,stamp,stamp))
            con.execute("INSERT INTO performance_daily(site_id,url,day,views,first_at,last_at) VALUES(?,?,?,1,?,?) ON CONFLICT(site_id,url,day) DO UPDATE SET views=views+1,last_at=excluded.last_at",(site_id,public_url,day,stamp,stamp))
            old_seconds,old_scroll,was_engaged=0,0,0
        else:
            old_seconds,old_scroll,was_engaged=previous["active_seconds"],previous["scroll_percent"],previous["engaged"]
        # A client's wall-clock jump cannot claim more active seconds than this
        # server has observed since its first accepted view (small send delay).
        start=previous["started_at"] if previous else stamp
        elapsed=max(0,int((datetime.now(timezone.utc)-datetime.fromisoformat(start)).total_seconds()))
        actual_seconds=max(old_seconds,min(seconds,elapsed+2))
        actual_scroll=max(old_scroll,scroll)
        eligible=bool(previous and previous["tracker_version"]==2)
        cohort=previous["cohort_day"] if eligible else day
        if version==2 and not eligible:
            con.execute("INSERT INTO performance_click_daily(site_id,url,day,eligible_views,scroll_sum,first_at,last_at) VALUES(?,?,?,1,?,?,?) ON CONFLICT(site_id,url,day) DO UPDATE SET eligible_views=eligible_views+1,scroll_sum=scroll_sum+excluded.scroll_sum,last_at=excluded.last_at",(site_id,public_url,cohort,actual_scroll,stamp,stamp))
            con.execute("UPDATE performance_sessions SET tracker_version=2,cohort_day=? WHERE site_id=? AND url=? AND session_hash=? AND period=?",(cohort,site_id,public_url,digest,period))
            eligible=True
        elif eligible and actual_scroll>old_scroll:
            con.execute("UPDATE performance_click_daily SET scroll_sum=scroll_sum+?,last_at=? WHERE site_id=? AND url=? AND day=?",(actual_scroll-old_scroll,stamp,site_id,public_url,cohort))
        if eligible:
            con.execute("INSERT INTO performance_click_installations VALUES(?,?,?,?) ON CONFLICT(site_id,url) DO UPDATE SET last_event_at=excluded.last_event_at",(site_id,public_url,stamp,stamp))
        engaged=int(actual_seconds>=30 and actual_scroll>=50)
        delta=actual_seconds-old_seconds
        con.execute("UPDATE performance_sessions SET active_seconds=?,scroll_percent=?,engaged=?,last_event_at=? WHERE site_id=? AND url=? AND session_hash=? AND period=?",(actual_seconds,actual_scroll,engaged,stamp,site_id,public_url,digest,period))
        if delta or engaged>was_engaged:
            con.execute("INSERT INTO performance_daily(site_id,url,day,engaged_reads,active_seconds,first_at,last_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(site_id,url,day) DO UPDATE SET engaged_reads=engaged_reads+excluded.engaged_reads,active_seconds=active_seconds+excluded.active_seconds,last_at=excluded.last_at",(site_id,public_url,day,max(0,engaged-was_engaged),delta,stamp,stamp))
        con.execute("INSERT INTO performance_installations VALUES(?,?,?,?) ON CONFLICT(site_id,url) DO UPDATE SET last_event_at=excluded.last_event_at",(site_id,public_url,stamp,stamp))
        _prune(con,site_id,config["retentionDays"])
    return {"accepted":True,"state":"recorded","duplicate":bool(previous and delta==0 and engaged==was_engaged)}


def save_queries(site_id,payload):
    init_schema()
    if not isinstance(payload,dict) or set(payload)-{"queries","country","device"}:raise ValueError("Takip sorgusu alanları geçersiz.")
    queries,country,device=payload.get("queries"),payload.get("country","ALL"),payload.get("device","ALL")
    if not isinstance(queries,list) or not 1<=len(queries)<=50 or any(not isinstance(query,str) or not query.strip() or len(query)>200 or any(ord(c)<32 for c in query) for query in queries):raise ValueError("En fazla 50 geçerli arama sorgusu ekleyin.")
    if not isinstance(country,str) or not (country=="ALL" or re.fullmatch(r"[a-z]{3}",country)) or device not in ("ALL","DESKTOP","MOBILE","TABLET"):raise ValueError("Ülke veya cihaz seçimi geçersiz.")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        _site(con,site_id)
        count=con.execute("SELECT count(*) FROM performance_queries WHERE site_id=?",(site_id,)).fetchone()[0]
        for query in dict.fromkeys(q.strip() for q in queries):
            if con.execute("SELECT 1 FROM performance_queries WHERE site_id=? AND query=? AND country=? AND device=?",(site_id,query,country,device)).fetchone():continue
            if count>=100:raise ValueError("Proje başına en fazla 100 sorgu takip edilir.")
            con.execute("INSERT INTO performance_queries VALUES(?,?,?,?,?,?)",(uuid.uuid4().hex,site_id,query,country,device,now()));count+=1
    return tracked_queries(site_id)


def tracked_queries(site_id):
    with db() as con:
        _site(con,site_id)
        return [{"id":row["id"],"query":row["query"],"country":row["country"],"device":row["device"],"createdAt":row["created_at"]} for row in con.execute("SELECT * FROM performance_queries WHERE site_id=? ORDER BY created_at,id",(site_id,))]


def delete_query(site_id,query_id):
    with db() as con:
        _site(con,site_id)
        if not con.execute("DELETE FROM performance_queries WHERE site_id=? AND id=?",(site_id,query_id)).rowcount:raise ValueError("Bu projeye ait takip sorgusu bulunamadı.")
    return {"deleted":True}


def capture_search_console(site_id,binding,data):
    """Post-commit hook called only with an actual validated Google response."""
    from . import google_integration as google
    init_schema()
    if data.get("source")!=SOURCE or data.get("dataState")!="final":raise ValueError("Sıralama geçmişi gerçek kesinleşmiş Google ölçümü olmalıdır.")
    retained={key:data.get(key) for key in ("source","property","range","dimensions","totals","truncated","aggregationType","dateTimezone","dataState","syncedAt","limitations")}
    rows=data.get("rows")
    if not isinstance(rows,list):raise ValueError("Google ölçüm satırları geçersiz.")
    retained["rows"]=rows[:MAX_HISTORY_ROWS]
    retained["historyTruncated"]=len(rows)>MAX_HISTORY_ROWS
    period_key=hashlib.sha256(dump([retained.get(key) for key in ("source","property","range","dimensions","aggregationType","dateTimezone","dataState")]).encode()).hexdigest()
    stamp=now()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        site=_site(con,site_id)
        row=con.execute("SELECT * FROM google_integrations WHERE site_id=?",(site_id,)).fetchone()
        current=hashlib.sha256((site_id+site["url"]+google.fingerprint(google._decode(row))).encode()).hexdigest() if row else None
        if current!=binding:raise ValueError("Google bağlantısı değişti; ölçüm geçmişe eklenmedi.")
        # Recheck tenant URL identities even though the original SC reader did.
        if any(not isinstance(item,dict) or not isinstance(item.get("dimensions"),dict) or not _own(site,item["dimensions"].get("page")) for item in rows):raise ValueError("Google geçmişinde başka projeye ait sayfa olamaz.")
        con.execute("INSERT INTO performance_sc_history VALUES(?,?,?,?,?,?) ON CONFLICT(site_id,binding,period_key) DO UPDATE SET data=excluded.data,synced_at=excluded.synced_at",(uuid.uuid4().hex,site_id,binding,period_key,dump(retained),stamp))
        config,_=_config(con,site_id)
        _prune(con,site_id,config["retentionDays"])
    return {"recorded":True,"rows":len(retained["rows"])}


def queue_rank_sync(site_id,*,daily=False):
    from . import google_integration as google,search_console
    config=get_config(site_id)
    public=google.public_config(site_id)
    missing=public["setup"]["missing"]["searchConsole"]
    if missing:return {"queued":False,"state":"needs_config","missing":missing,"requests":[]}
    if not tracked_queries(site_id):return {"queued":False,"state":"queries_required","requests":[]}
    site=google.site(site_id)
    local_day=datetime.now(ZoneInfo(site.get("timezone","Europe/Istanbul"))).date().isoformat()
    if daily:
        with db() as con:
            saved=con.execute("SELECT data FROM performance_rank_daily WHERE site_id=? AND local_date=?",(site_id,local_day)).fetchone()
        if saved:return {"queued":False,"state":"already_scheduled",**json.loads(saved["data"])}
    n=config["rankPeriodDays"]
    end=datetime.now(ZoneInfo("America/Los_Angeles")).date()-timedelta(days=3)
    requests=[]
    for last in (end-timedelta(days=n),end):
        requests.append(search_console.queue_sync(site_id,{"startDate":(last-timedelta(days=n-1)).isoformat(),"endDate":last.isoformat(),"dimensions":["query","page","country","device"]}))
    result={"queued":True,"state":"queued","requests":requests,"source":SOURCE,"periodDays":n}
    if daily:
        with db() as con:con.execute("INSERT INTO performance_rank_daily VALUES(?,?,?) ON CONFLICT(site_id,local_date) DO NOTHING",(site_id,local_day,dump({"requests":requests})))
    return result


def queue_due(site_id):
    if not get_config(site_id)["enabled"]:return None
    return queue_rank_sync(site_id,daily=True)


def _metrics(rows):
    clicks=sum(row["clicks"] for row in rows)
    impressions=sum(row["impressions"] for row in rows)
    return {"clicks":clicks,"impressions":impressions,"ctr":clicks/impressions if impressions else None,"position":sum(row["position"]*row["impressions"] for row in rows)/impressions if impressions else None}


def _group(rows,dimension):
    groups={}
    for row in rows:
        key=row.get("dimensions",{}).get(dimension)
        if isinstance(key,str):groups.setdefault(key,[]).append(row)
    return [{dimension:key,**_metrics(values)} for key,values in sorted(groups.items())][:200]


def _click_metrics(rows,observed):
    if not observed:return {"linkClicks":None,"clickingSessions":None,"clickEligibleSessions":None,"linkClickRate":None}
    eligible=sum(row["eligible_views"] for row in rows)
    clicking=sum(row["clicking_sessions"] for row in rows)
    return {"linkClicks":sum(row["link_clicks"] for row in rows),"clickingSessions":clicking,"clickEligibleSessions":eligible,"linkClickRate":clicking/eligible if eligible else None}


def _reading(con,site,days,config):
    end=datetime.now(timezone.utc).date();start=end-timedelta(days=days-1)
    articles=_articles(con,site)
    rows=[dict(row) for row in con.execute("SELECT * FROM performance_daily WHERE site_id=? AND day>=? AND day<=? ORDER BY day",(site["id"],start.isoformat(),end.isoformat()))]
    observed={row["url"]:dict(row) for row in con.execute("SELECT * FROM performance_installations WHERE site_id=?",(site["id"],))}
    first=con.execute("SELECT min(first_event_at),max(last_event_at) FROM performance_installations WHERE site_id=?",(site["id"],)).fetchone()
    active=bool(first[0])
    totals={"views":sum(row["views"] for row in rows),"engagedReads":sum(row["engaged_reads"] for row in rows),"activeSeconds":sum(row["active_seconds"] for row in rows)} if active else {"views":None,"engagedReads":None,"activeSeconds":None}
    grouped={}
    for row in rows:grouped.setdefault(row["url"],[]).append(row)
    items=[]
    for url,entry in articles.items():
        measures=grouped.pop(url,[])
        installed=observed.get(url)
        items.append({**entry,"currentlyPublished":True,"trackingState":"observed" if installed else "not_observed","trackingStartedAt":installed["first_event_at"] if installed else None,"views":sum(row["views"] for row in measures) if installed else None,"engagedReads":sum(row["engaged_reads"] for row in measures) if installed else None,"activeSeconds":sum(row["active_seconds"] for row in measures) if installed else None,"lastReadAt":installed["last_event_at"] if installed else None})
    # Historical totals survive later unpublishing/deletion; label these URLs.
    for url,measures in grouped.items():items.append({"url":url,"title":url,"contentId":None,"source":"historical_reading","currentlyPublished":False,"views":sum(row["views"] for row in measures),"engagedReads":sum(row["engaged_reads"] for row in measures),"activeSeconds":sum(row["active_seconds"] for row in measures),"lastReadAt":max(row["last_at"] for row in measures)})
    daily={}
    for row in rows:
        values=daily.setdefault(row["day"],{"date":row["day"],"views":0,"engagedReads":0,"activeSeconds":0})
        for source,target in (("views","views"),("engaged_reads","engagedReads"),("active_seconds","activeSeconds")):values[target]+=row[source]
    click_rows=[dict(row) for row in con.execute("SELECT * FROM performance_click_daily WHERE site_id=? AND day>=? AND day<=?",(site["id"],start.isoformat(),end.isoformat()))]
    click_observed={row["url"]:dict(row) for row in con.execute("SELECT * FROM performance_click_installations WHERE site_id=?",(site["id"],))}
    click_by_url={};click_by_day={}
    for row in click_rows:
        click_by_url.setdefault(row["url"],[]).append(row)
        click_by_day.setdefault(row["day"],[]).append(row)
    for item in items:
        installed=click_observed.get(item["url"])
        item.update(_click_metrics(click_by_url.get(item["url"],[]),bool(installed)),clickTrackingState="observed" if installed else "not_observed",clickTrackingStartedAt=installed["first_event_at"] if installed else None)
    click_start=min((value["first_event_at"] for value in click_observed.values()),default=None)
    clicks={"state":"disabled" if not config["enabled"] else "collecting" if click_start else "not_installed","trackingStartedAt":click_start,"totals":_click_metrics(click_rows,bool(click_start)),"daily":[{"date":day,**_click_metrics(values,True)} for day,values in sorted(click_by_day.items())],"limitations":CLICK_LIMITATIONS}
    return {"state":"disabled" if not config["enabled"] else "collecting" if active else "not_installed","period":{"startDate":start.isoformat(),"endDate":end.isoformat(),"timezone":"UTC"},"trackingStartedAt":first[0],"lastEventAt":first[1],"totals":totals,"articles":sorted(items,key=lambda item:item.get("views") or 0,reverse=True)[:200],"articleCount":len(items),"truncated":len(items)>200,"daily":list(daily.values()),"clicks":clicks,"limitations":READ_LIMITATIONS}


def article_report(site_id,url,days=28):
    if type(days) is not int or not 1<=days<=90:raise ValueError("Ölçüm dönemi 1–90 gün olmalıdır.")
    public_url=_url(url);init_schema()
    end=datetime.now(timezone.utc).date();start=end-timedelta(days=days-1)
    with db() as con:
        site=_site(con,site_id)
        if not _own(site,public_url):raise ValueError("Yazı adresi bu projeye ait değil.")
        article=_article(con,site,public_url)
        installation=con.execute("SELECT * FROM performance_installations WHERE site_id=? AND url=?",(site_id,public_url)).fetchone()
        if not article and not installation:raise ValueError("Bu proje için bilinen yayımlanmış yazı veya geçmiş ölçüm bulunamadı.")
        click_installation=con.execute("SELECT * FROM performance_click_installations WHERE site_id=? AND url=?",(site_id,public_url)).fetchone()
        rows=[dict(row) for row in con.execute("SELECT * FROM performance_daily WHERE site_id=? AND url=? AND day>=? AND day<=? ORDER BY day",(site_id,public_url,start.isoformat(),end.isoformat()))]
        clicks=[dict(row) for row in con.execute("SELECT * FROM performance_click_daily WHERE site_id=? AND url=? AND day>=? AND day<=? ORDER BY day",(site_id,public_url,start.isoformat(),end.isoformat()))]
        targets=con.execute("SELECT target_url,sum(clicks) clicks,sum(clicking_sessions) clicking_sessions,max(last_at) last_at FROM performance_link_daily WHERE site_id=? AND url=? AND day>=? AND day<=? GROUP BY target_url ORDER BY clicks DESC,target_url LIMIT 201",(site_id,public_url,start.isoformat(),end.isoformat())).fetchall()
        links=[]
        for row in targets[:200]:
            try:target=_target(con,site,row["target_url"]);known=True
            except ValueError:
                previous=con.execute("SELECT title,kind FROM performance_link_daily WHERE site_id=? AND url=? AND target_url=? ORDER BY last_at DESC LIMIT 1",(site_id,public_url,row["target_url"])).fetchone()
                target={"url":row["target_url"],"title":previous["title"],"kind":previous["kind"]};known=False
            links.append({**target,"clicks":row["clicks"],"clickingSessions":row["clicking_sessions"],"lastClickedAt":row["last_at"],"currentlyKnown":known})
    measured=bool(installation);click_measured=bool(click_installation)
    totals={"views":sum(row["views"] for row in rows) if measured else None,"engagedReads":sum(row["engaged_reads"] for row in rows) if measured else None,"activeSeconds":sum(row["active_seconds"] for row in rows) if measured else None,**_click_metrics(clicks,click_measured)}
    totals["averageActiveSeconds"]=round(totals["activeSeconds"]/totals["views"],1) if totals["views"] else None
    totals["averageScrollPercent"]=round(sum(row["scroll_sum"] for row in clicks)/totals["clickEligibleSessions"],1) if totals["clickEligibleSessions"] else None
    by_day={row["day"]:row for row in rows};click_day={row["day"]:row for row in clicks};daily=[]
    for index in range(days):
        day=(start+timedelta(days=index)).isoformat();row=by_day.get(day,{"views":0,"engaged_reads":0,"active_seconds":0})
        observed=measured and day>=installation["first_event_at"][:10]
        observed_click=click_measured and day>=click_installation["first_event_at"][:10]
        values={"date":day,"views":row["views"] if observed else None,"engagedReads":row["engaged_reads"] if observed else None,"activeSeconds":row["active_seconds"] if observed else None,**_click_metrics([click_day[day]] if day in click_day else [],observed_click)}
        daily.append(values)
    descriptor={"url":public_url,"title":article["title"] if article else public_url,"contentId":article["contentId"] if article else None,"source":"published_or_observed_article" if article else "historical_reading","currentlyPublished":bool(article)}
    return {"siteId":site_id,"article":descriptor,"period":{"startDate":start.isoformat(),"endDate":end.isoformat(),"days":days,"timezone":"UTC"},"trackingState":"observed" if measured else "not_observed","trackingStartedAt":installation["first_event_at"] if measured else None,"clickTrackingState":"observed" if click_measured else "not_observed","clickTrackingStartedAt":click_installation["first_event_at"] if click_measured else None,"totals":totals,"daily":daily,"links":links,"linksTruncated":len(targets)>200,"limitations":READ_LIMITATIONS+CLICK_LIMITATIONS}


def _rankings(site_id,history,queries,config,connected):
    datasets=[]
    for value in history:
        if set(value.get("dimensions") or [])!={"query","page","country","device"}:continue
        try:
            bounds=value["range"]
            if (date.fromisoformat(bounds["endDate"])-date.fromisoformat(bounds["startDate"])).days+1!=config["rankPeriodDays"]:continue
        except (KeyError,ValueError,TypeError):continue
        datasets.append(value)
    datasets.sort(key=lambda item:(item["range"]["endDate"],item.get("syncedAt", "")),reverse=True)
    comparisons=[];points=[]
    current=datasets[0] if datasets else None
    for tracked in queries:
        def matches(row):
            dims=row.get("dimensions",{})
            return dims.get("query")==tracked["query"] and (tracked["country"]=="ALL" or dims.get("country")==tracked["country"]) and (tracked["device"]=="ALL" or dims.get("device")==tracked["device"])
        current_rows=[row for row in current.get("rows",[]) if matches(row)] if current else []
        if not current_rows:
            comparisons.append({"id":tracked["id"],"query":tracked["query"],"page":None,"country":tracked["country"],"device":tracked["device"],"source":SOURCE,"state":"no_measurement","baseline":None,"current":None,"deltaPosition":None,"improved":None,"comparable":False})
            continue
        for row in current_rows[:50]:
            dims=row["dimensions"]
            prior=None;prior_row=None
            for snapshot in datasets[1:]:
                if snapshot["range"]["endDate"]>=current["range"]["startDate"] or any(snapshot.get(key)!=current.get(key) for key in ("property","aggregationType","dateTimezone","dataState")):continue
                found=next((r for r in snapshot.get("rows",[]) if r.get("dimensions")==dims),None)
                if found is not None:prior,prior_row=snapshot,found;break
            def point(snapshot,metric):return {**snapshot["range"],**_metrics([metric])} if snapshot is not None and metric is not None else None
            before,after=point(prior,prior_row),point(current,row)
            comparable=bool(before and before["position"] is not None and after["position"] is not None)
            delta=before["position"]-after["position"] if comparable else None
            comparisons.append({"id":tracked["id"],**dims,"source":SOURCE,"state":"comparable" if comparable else "baseline_pending","baseline":before,"current":after,"deltaPosition":delta,"improved":delta>0 if delta is not None else None,"comparable":comparable,"coverage":"returned_rows_only","truncated":bool(current.get("truncated") or current.get("historyTruncated") or prior and (prior.get("truncated") or prior.get("historyTruncated")))})
        for snapshot in datasets[:30]:
            for row in snapshot.get("rows",[]):
                if matches(row):points.append({"id":tracked["id"],**row["dimensions"],**snapshot["range"],**_metrics([row]),"source":SOURCE})
    return {"state":"not_configured" if not connected else "queries_required" if not queries else "measured" if current else "pending","source":SOURCE,"trackedQueries":queries,"comparisons":comparisons[:200],"history":points[:600],"truncated":len(comparisons)>200 or len(points)>600,"limitations":RANK_LIMITATIONS}


def report(site_id,days=28):
    from . import google_integration as google,search_console
    if type(days) is not int or not 1<=days<=90:raise ValueError("Ölçüm dönemi 1–90 gün olmalıdır.")
    init_schema();google.init_schema();search_console.init_schema()
    summary=search_console.summary(site_id)
    binding=google.binding(site_id)
    with db() as con:
        site=_site(con,site_id);config,_=_config(con,site_id)
        reading=_reading(con,site,days,config)
        history=[json.loads(row["data"]) for row in con.execute("SELECT data FROM performance_sc_history WHERE site_id=? AND binding=? ORDER BY synced_at DESC LIMIT 180",(site_id,binding))]
    data=summary.get("data")
    rows=data.get("rows",[]) if data else []
    state="stale_configuration" if summary.get("staleConfiguration") else "not_configured" if summary.get("missing") else "synced" if data else "pending"
    console={"state":state,"connection":summary["connection"],"missing":summary["missing"],"source":SOURCE,"range":data.get("range") if data else None,"totals":data.get("totals") if data else None,"rows":rows[:200],"daily":_group(rows,"date"),"queries":_group(rows,"query"),"pages":_group(rows,"page"),"truncated":bool(data and (data.get("truncated") or len(rows)>200)),"coverage":"returned_rows_only","syncedAt":data.get("syncedAt") if data else None,"limitations":(data.get("limitations",[]) if data else [])+RANK_LIMITATIONS}
    return {"siteId":site_id,"config":config,"reading":reading,"searchConsole":console,"rankings":_rankings(site_id,history,tracked_queries(site_id),config,not summary.get("missing")),"limitations":["Okuma sinyalleri, arama gösterimleri ve ortalama konum farklı kaynaklardır; birbirinin yerine geçmez."]}
