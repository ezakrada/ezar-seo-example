"""One known-ID tracker insertion per existing verified ikas article.

prepare performs no upstream write. reconcile never creates a record, changes
editorial payloads or touches the hub. Native and full public HTML must converge
before the local ledger records installation. Browser counters are not simulated.
"""
import hashlib
import json
import os
import re

from bs4 import BeautifulSoup

from . import editorial_corrections as editorial,engine,ikas,performance,technical_seo as technical
from .db import db,dump,now,site_record
from .network import NetworkError
from .security import decrypt

MAX_WRITES=3


def init_schema():
    editorial.init_schema()
    performance.init_schema()
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS performance_file_installs(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,content_id TEXT NOT NULL REFERENCES contents(id) ON DELETE CASCADE,request_key TEXT NOT NULL,status TEXT NOT NULL,data TEXT NOT NULL,before_data TEXT NOT NULL,after_html TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(site_id,content_id,request_key));
        CREATE UNIQUE INDEX IF NOT EXISTS performance_file_active ON performance_file_installs(content_id) WHERE status IN ('prepared','submitting','pending');
        """)


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _load(site_id,identifier):
    with db() as con:
        row=con.execute("SELECT * FROM performance_file_installs WHERE site_id=? AND id=?",(site_id,identifier)).fetchone()
    if not row:raise ValueError("Sayaç kurulumu bu projeye ait değil.")
    return {**dict(row),"data":json.loads(row["data"]),"before_data":json.loads(row["before_data"])}


def _summary(row):
    data=row["data"]
    return {"installationId":row["id"],"siteId":row["site_id"],"contentId":row["content_id"],"status":row["status"],"url":data["target"]["url"],"scriptId":data["target"]["id"],"writeAttempts":data.get("writeAttempts",0),"beforeHash":data["beforeHash"],"trackingHash":data["afterHash"],"writeAccepted":data.get("writeAccepted",False)}


def _idle(con,site_id,content_id):
    editorial._idle(con,site_id,content_id)
    if con.execute("SELECT 1 FROM editorial_corrections WHERE site_id=? AND content_id=? AND status IN ('prepared','submitting','pending','content_verified','hub_pending')",(site_id,content_id)).fetchone():raise ValueError("Bu makalede içerik düzeltmesi bekliyor; sayaç üzerine yazamaz.")
    if con.execute("SELECT 1 FROM technical_revisions WHERE site_id=? AND json_extract(data,'$.target.adapter')='ikas_file' AND json_extract(data,'$.target.key')=? AND status IN ('submitting','pending','verification_failed')",(site_id,content_id)).fetchone():raise ValueError("Bu makalede teknik değişiklik bekliyor; sayaç üzerine yazamaz.")


def _guard(row):
    with db() as con:
        _guard_transaction(con,row)


def _guard_transaction(con,row):
    current=site_record(con.execute("SELECT * FROM sites WHERE id=?",(row["site_id"],)).fetchone(),True)
    if not current:raise ValueError("Proje bulunamadı.")
    current["_secrets"]={key:decrypt(value) for key,value in current["_secrets"].items()}
    if ikas._configuration_snapshot(current)!=row["data"]["configuration"] or not ikas.file_ready(current):raise ValueError("Sayaç kurulumunun mağaza bağlantısı değişti.")
    tracker=con.execute("SELECT data,secret FROM performance_config WHERE site_id=?",(row["site_id"],)).fetchone()
    if not tracker or json.loads(tracker["data"]).get("enabled",True) is not True or _hash(decrypt(tracker["secret"]))!=row["data"].get("trackingKeyHash") or os.getenv("SEO_ORIGIN","").rstrip("/")!=row["data"].get("trackingBase"):raise ValueError("Sayaç bağlantısı veya ölçüm izni değişti.")
    _idle(con,row["site_id"],row["content_id"])
    if editorial._records(con,row["site_id"],row["content_id"])!=(row["before_data"]["content"],row["before_data"]["ledger"]):raise ValueError("İçerik veya yayın defteri kurulum sırasında değişti.")
    return current


def _save(row,status):
    with db() as con:
        changed=con.execute("UPDATE performance_file_installs SET status=?,data=?,updated_at=? WHERE id=? AND site_id=? AND status=?",(status,dump(row["data"]),now(),row["id"],row["site_id"],row["status"])).rowcount
        if not changed:raise ValueError("Sayaç kurulum günlüğü başka işlemde değişti.")
    row["status"]=status
    return _summary(row)


def _insert_markup(source,markup,site_id,content_id,url):
    soup=BeautifulSoup(source,"html.parser")
    expected=BeautifulSoup(markup,"html.parser").script
    scripts=[tag for tag in soup.find_all("script",src=True) if "/public/performance/tracker.js" in str(tag.get("src"))]
    if scripts:
        if len(scripts)!=1 or any(scripts[0].get(key)!=value for key,value in expected.attrs.items()):raise ValueError("Mevcut sayaç başka adres, anahtar veya projeye ait; körlemesine değiştirilmedi.")
        return source
    endings=list(re.finditer(r"</body\s*>",source,re.I))
    if len(endings)!=1 or len(soup.find_all("body"))!=1:raise ValueError("Makalenin tekil HTML gövdesi bulunamadı.")
    boundary=endings[0].start()
    desired=source[:boundary]+markup+"\n"+source[boundary:]
    # A literal insertion keeps all prior document bytes (including schema,
    # headings, text, metadata and links) rather than serializing the whole DOM.
    if desired.replace(markup+"\n","",1)!=source:raise ValueError("Sayaç dışında belge değişikliği engellendi.")
    return desired


def prepare(site_id,content_id):
    init_schema()
    with technical._lease(site_id):
        site=engine.get_site(site_id,True)
        if site.get("connectionType")!="ikas" or not ikas.file_ready(site):raise ValueError("Kurulum güncel doğrulanmış İkas FILE bağlantısı gerektirir.")
        with db() as con:
            _idle(con,site_id,content_id)
            content,ledger=editorial._records(con,site_id,content_id)
            pending=con.execute("SELECT id FROM performance_file_installs WHERE site_id=? AND content_id=? AND status IN ('prepared','submitting','pending')",(site_id,content_id)).fetchone()
        if pending:
            row=_load(site_id,pending["id"]);_guard(row)
            return _summary(row)
        publication=json.loads(ledger["data"]);item=json.loads(content["data"])
        if content["status"]!="published" or ledger["status"]!="verified" or publication.get("kind")!="content" or publication.get("verified") is not True or publication.get("fingerprint")!=ikas._fingerprint(site) or not publication.get("scriptId") or content["published_url"]!=publication.get("url") or not engine.same_origin(site["url"],publication["url"]):raise ValueError("Yalnız bu mağazanın mevcut doğrulanmış makale FILE kaydı kurulabilir.")
        if publication.get("item",{}).get("html")!=item.get("html") or publication.get("item",{}).get("title")!=item.get("title") or ledger["payload_hash"]!=_hash(dump(publication["item"])):raise ValueError("Makale gövdesi ve sabit yayın isteği aynı sürümde değil.")
        target={"adapter":"ikas_file","key":content_id,"id":publication["scriptId"],"fileName":publication["fileName"],"contentId":publication["contentId"],"url":publication["url"]}
        native=technical._read(site,target)
        source=native["values"]["html"]
        editorial._public(site,target,source)
        soup=BeautifulSoup(source,"html.parser")
        if not soup.h1 or soup.h1.get_text(" ",strip=True)!=item["title"]:raise ValueError("Canlı makale başlığı yayın defteriyle eşleşmiyor.")
        prose=soup.select("article.article > div.prose")
        from .ikas_render import render_article
        expected=BeautifulSoup(render_article(site,publication["item"],target["contentId"],target["url"],site["url"].rstrip("/")+"/"+ikas.HUB_FILE),"html.parser").select_one("article.article > div.prose")
        if len(prose)!=1 or str(prose[0])!=str(expected):raise ValueError("Canlı makale gövdesi yayın defteriyle eşleşmiyor.")
        tracking_key=performance.ensure_tracking_key(site_id)
        tracking_base=os.getenv("SEO_ORIGIN","").rstrip("/")
        markup=performance.tracking_script(site_id,content_id,target["url"],tracking_key,tracking_base)
        desired=_insert_markup(source,markup,site_id,content_id,target["url"])
        if len(desired.encode())>technical.MAX_HTML:raise ValueError("Sayaçlı HTML güvenli boyut sınırını aşıyor.")
        configuration=ikas._configuration_snapshot(site)
        if desired==source and publication.get("trackingHash")==_hash(source) and publication.get("trackingInstallationId"):
            prior=_load(site_id,publication["trackingInstallationId"])
            if prior["status"]=="completed" and prior["content_id"]==content_id and prior["data"]["configuration"]==configuration and prior["data"]["afterHash"]==_hash(source):return _summary(prior)
        request_key=_hash(dump([configuration,_hash(source),_hash(desired)]))
        with db() as con:
            existing=con.execute("SELECT id FROM performance_file_installs WHERE site_id=? AND content_id=? AND request_key=?",(site_id,content_id,request_key)).fetchone()
        if existing:return _summary(_load(site_id,existing["id"]))
        stamp=now();row={"id":engine.ident(),"site_id":site_id,"content_id":content_id,"status":"prepared","data":{"configuration":configuration,"trackingKeyHash":_hash(tracking_key),"trackingBase":tracking_base,"target":target,"sourceVersion":native.get("version"),"beforeHash":_hash(source),"afterHash":_hash(desired),"writeAttempts":0},"before_data":{"content":content,"ledger":ledger,"nativeHtml":source},"after_html":desired}
        with db() as con:
            con.execute("BEGIN IMMEDIATE");_guard_transaction(con,row)
            con.execute("INSERT INTO performance_file_installs VALUES(?,?,?,?,?,?,?,?,?,?)",(row["id"],site_id,content_id,request_key,"prepared",dump(row["data"]),dump(row["before_data"]),desired,stamp,stamp))
        return _summary(row)


def reconcile(site_id,installation_id):
    init_schema();row=_load(site_id,installation_id)
    if row["status"] in ("completed","conflict","needs_permission"):return _summary(row)
    with technical._lease(site_id):
        try:
            site=engine.get_site(site_id,True);_guard(row)
            target=row["data"]["target"];native=technical._read(site,target)
            current=native["values"]["html"];desired=row["after_html"]
            if current!=desired:
                if current!=row["before_data"]["nativeHtml"] or native.get("version")!=row["data"].get("sourceVersion"):raise ValueError("İkas kaynak dosyası dışarıdan değişti; sayaç üzerine yazmadı.")
                if row["data"].get("writeAccepted") or row["data"]["writeAttempts"]>=MAX_WRITES:return _save(row,"pending")
                editorial._public(site,target,current);_guard(row)
                row["data"]["writeAttempts"]+=1;_save(row,"submitting")
                technical._write(site,target,{"html":desired},["html"])
                row["data"]["writeAccepted"]=True;_save(row,"pending")
            if technical._read(site,target)["values"]["html"]!=desired:return _save(row,"pending")
            editorial._public(site,target,desired)
            with db() as con:
                con.execute("BEGIN IMMEDIATE");_guard_transaction(con,row)
                publication=json.loads(row["before_data"]["ledger"]["data"])
                publication.update(trackingHash=row["data"]["afterHash"],trackingInstallationId=row["id"],trackingVerifiedAt=now())
                if not con.execute("UPDATE ikas_publications SET data=?,updated_at=? WHERE site_id=? AND publication_key=? AND data=? AND payload_hash=? AND status='verified'",(dump(publication),now(),site_id,row["content_id"],row["before_data"]["ledger"]["data"],row["before_data"]["ledger"]["payload_hash"])).rowcount:raise ValueError("Yayın defteri değişti; sayaç doğrulaması kaydedilmedi.")
                if not con.execute("UPDATE performance_file_installs SET status='completed',data=?,updated_at=? WHERE id=? AND site_id=? AND status=?",(dump(row["data"]),now(),row["id"],site_id,row["status"])).rowcount:raise ValueError("Kurulum günlüğü değişti.")
            row["status"]="completed";return _summary(row)
        except NetworkError:return _save(row,"pending")
        except technical.PermissionRequired:return _save(row,"needs_permission")
        except ValueError:
            _save(row,"conflict");raise


def known_articles(site_id):
    with db() as con:
        return [row["id"] for row in con.execute("SELECT c.id FROM contents c JOIN ikas_publications p ON p.site_id=c.site_id AND p.publication_key=c.id WHERE c.site_id=? AND c.status='published' AND p.status='verified' ORDER BY c.created_at",(site_id,))]
