"""Source-backed Search campaigns. All remote objects are PAUSED; no launch API."""
import hashlib
import json
import re
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from . import evidence, google_integration as google
from .db import db, dump, now

EDITABLE = {"landingUrl","name","dailyBudgetMicros","cpcBidMicros","keywords","headlines","descriptions","euPoliticalAdvertising"}
POLITICAL = {"DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING","CONTAINS_EU_POLITICAL_ADVERTISING"}


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS sem_campaigns(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL,state TEXT NOT NULL,origin TEXT NOT NULL DEFAULT 'manual',operator_edited INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_sem_site ON sem_campaigns(site_id,updated_at DESC);
        CREATE TABLE IF NOT EXISTS google_daily(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,kind TEXT NOT NULL,local_date TEXT NOT NULL,ref_id TEXT NOT NULL,PRIMARY KEY(site_id,kind,local_date));
        """)


def _engine():
    from . import engine
    return engine


def _pages(site_id):
    site = google.site(site_id)
    return evidence.ordered_pages(site,_engine().inventory(site_id))


def _text(value,limit):
    if not isinstance(value,str) or not value.strip() or len(value.strip())>limit or any(ord(c)<32 or ord(c)==127 for c in value):
        raise ValueError("Kampanya metni geçersiz veya izin verilen uzunluğu aşıyor.")
    return value.strip()


def _list(value,minimum,maximum,limit):
    if not isinstance(value,list) or not minimum<=len(value)<=maximum:
        raise ValueError("Kampanya metin/adet sınırı geçersiz.")
    result = list(dict.fromkeys(_text(item,limit) for item in value))
    if len(result)<minimum:
        raise ValueError("Farklı başlık ve açıklamaları tamamlayın.")
    return result


def _norm(value):
    return " ".join(str(value).casefold().split())


def _source(site_id,url=None):
    pages = _pages(site_id)
    if not pages:
        raise ValueError("SEM kampanyası için bu siteye ait aktif ve doğrulanmış bir ürün/hizmet sayfası gerekir.")
    source = next((page for page in pages if page["url"]==url),None) if url else next((page for page in pages if page.get("type") in ("product","service")),pages[0])
    if not source:
        raise ValueError("Kampanya hedefi bu sitenin aktif, doğrulanmış envanterinde bulunamadı.")
    return source


def _verify_landing(site_id,url):
    site = google.site(site_id)
    response = _engine().request(url,timeout=20,max_bytes=2_000_000)
    if response["status"]!=200 or not _engine().same_origin(site["url"],response["url"]) or "text/html" not in response["headers"].get("content-type","").lower():
        raise ValueError("Reklam hedefi kendi alan adında HTTP 200 HTML sayfası olarak doğrulanamadı.")
    soup = BeautifulSoup(response["body"],"html.parser")
    if any(re.search(r"\bnoindex\b",str(meta.get("content","")),re.I) for meta in soup.find_all("meta",attrs={"name":re.compile("^robots$",re.I)})):
        raise ValueError("Noindex test/kurulum sayfası reklam hedefi yapılamaz.")
    return True


def _plan_evidence(site_id,pages):
    from .profiling import page_corpus
    sources = {page["url"]:page for page in pages}
    with db() as con:
        rows = con.execute("SELECT data FROM contents WHERE site_id=? ORDER BY created_at DESC LIMIT 20",(site_id,)).fetchall()
    result = []
    for row in rows:
        plan = json.loads(row["data"]).get("plan",{})
        entries = plan.get("sem",[]) if isinstance(plan,dict) else []
        for item in entries if isinstance(entries,list) else []:
            if not isinstance(item,dict) or item.get("evidenceUrl") not in sources or not isinstance(item.get("evidence"),str) or not item["evidence"].strip():
                continue
            if _norm(item["evidence"]) not in _norm(page_corpus(sources[item["evidenceUrl"]])):
                continue
            result.append({"action":str(item.get("action",""))[:1000],"evidence":item["evidence"][:1000],"evidenceUrl":item["evidenceUrl"]})
            if len(result)>=5:
                return result
    return result


def _defaults(site_id,source):
    site = google.site(site_id)
    title = str(source.get("title") or site["name"])
    headers = list(dict.fromkeys([str(site.get("name") or "Ürün Kataloğu")[:30],title[:30],"Ürün Bilgilerini İnceleyin","Kataloğu İnceleyin","Ürün Kataloğunu Keşfedin"]))[:3]
    text = " ".join(str(source.get("text","")).split())
    descriptions = list(dict.fromkeys([text[:90] if len(text)>=10 else "Ürün bilgilerini ve kullanım ayrıntılarını web sitesinde inceleyin.","Seçenekleri ve üreticinin açıkladığı ürün bilgilerini karşılaştırın.","Güncel ürün bilgilerini ve kullanım ayrıntılarını katalogdan inceleyin."]))[:2]
    return {"name":(site.get("name") or "Web sitesi")[:80]+" · "+title[:60],"landingUrl":source["url"],"keywords":[title[:80]],"headlines":headers,"descriptions":descriptions,"dailyBudgetMicros":None,"cpcBidMicros":None,"euPoliticalAdvertising":None}


def _clean(site_id,payload,base=None):
    if not isinstance(payload,dict) or set(payload)-EDITABLE:
        raise ValueError("Bilinmeyen SEM kampanya alanı.")
    source = _source(site_id,payload.get("landingUrl") or (base or {}).get("landingUrl"))
    result = {**(_defaults(site_id,source) if base is None else base),**payload}
    result["landingUrl"] = source["url"]
    result["name"] = _text(result["name"],150)
    result["keywords"] = _list(result["keywords"],1,20,80)
    corpus = _norm(str(source.get("title",""))+" "+str(source.get("text","")))
    if any(_norm(keyword) not in corpus for keyword in result["keywords"]):
        raise ValueError("Anahtar kelimeler hedef sayfanın doğrulanmış ürün/hizmet metninde bulunmalıdır.")
    result["headlines"] = _list(result["headlines"],3,15,30)
    result["descriptions"] = _list(result["descriptions"],2,4,90)
    for field,maximum in (("dailyBudgetMicros",1_000_000_000_000),("cpcBidMicros",100_000_000_000)):
        value = result.get(field)
        if value is not None and (isinstance(value,bool) or not isinstance(value,int) or not 1<=value<=maximum):
            raise ValueError("Bütçe ve tıklama teklifi pozitif tam sayı mikro para birimi olmalıdır.")
    if result.get("euPoliticalAdvertising") is not None and result["euPoliticalAdvertising"] not in POLITICAL:
        raise ValueError("AB siyasi reklam beyanını seçin.")
    result["sources"] = [{"url":source["url"],"title":str(source.get("title",""))[:500]}]
    result["planEvidence"] = _plan_evidence(site_id,_pages(site_id))
    result["channel"] = "SEARCH"
    result["remoteStatus"] = "PAUSED"
    result["currencyCode"] = google.load(site_id)["states"].get("googleAds",{}).get("currencyCode")
    return result


def _missing(data):
    return [field for field in ("dailyBudgetMicros","cpcBidMicros","euPoliticalAdvertising") if data.get(field) is None]


def _record(row):
    return {**json.loads(row["data"]),"id":row["id"],"siteId":row["site_id"],"state":row["state"],"origin":row["origin"],"operatorEdited":bool(row["operator_edited"]),"createdAt":row["created_at"],"updatedAt":row["updated_at"],"missing":_missing(json.loads(row["data"]))}


def get_campaign(site_id,campaign_id):
    google.site(site_id)
    with db() as con:
        row = con.execute("SELECT * FROM sem_campaigns WHERE id=? AND site_id=?",(campaign_id,site_id)).fetchone()
    if not row:
        raise ValueError("Bu siteye ait SEM kampanyası bulunamadı.")
    return _record(row)


def overview(site_id):
    connection = google.public_config(site_id)
    with db() as con:
        drafts = [_record(row) for row in con.execute("SELECT * FROM sem_campaigns WHERE site_id=? ORDER BY updated_at DESC LIMIT 100",(site_id,))]
    return {"siteId":site_id,"connection":connection["states"].get("googleAds",{"state":"not_configured","verified":False}),"missingCredentials":connection["setup"]["missing"]["googleAds"],"drafts":drafts,"capabilities":{"sourceBackedDrafts":True,"googleValidateOnly":True,"createPaused":True,"launchEnabled":False,"spendEnabled":False},"guidance":["Taslaklar yalnızca bu sitenin aktif envanteri ve kanıtlı SEM önerileriyle hazırlanır.","Bütçe, tıklama teklifi ve AB siyasi reklam beyanını operatör tamamlar; sistem bütçe tahmin etmez.","Google doğrulaması validateOnly kullanır. Gerçek oluşturma kampanya, reklam grubu ve reklamı PAUSED durumunda oluşturur.","Bu merkez reklam başlatmaz ve bütçe harcamasını etkinleştiren bir uç nokta sunmaz."]}


def create_draft(site_id,payload=None,*,origin="manual"):
    clean = _clean(site_id,payload or {})
    campaign_id = uuid.uuid4().hex
    clean["remoteName"] = clean["name"][:110]+" [EZARSEO "+campaign_id[:12]+"]"
    with db() as con:
        con.execute("INSERT INTO sem_campaigns VALUES(?,?,?,'draft',?,0,?,?)",(campaign_id,site_id,dump(clean),origin,now(),now()))
    return get_campaign(site_id,campaign_id)


def update_draft(site_id,campaign_id,payload):
    original = get_campaign(site_id,campaign_id)
    if original["state"] not in ("draft","validated","validation_failed"):
        raise ValueError("Uzak kayda gönderilmiş veya sonucu belirsiz kampanya düzenlenemez.")
    clean = _clean(site_id,payload,{key:value for key,value in original.items() if key in EDITABLE})
    clean["remoteName"] = clean["name"][:110]+" [EZARSEO "+campaign_id[:12]+"]"
    with db() as con:
        changed = con.execute("UPDATE sem_campaigns SET data=?,state='draft',operator_edited=1,updated_at=? WHERE id=? AND site_id=? AND state IN ('draft','validated','validation_failed')",(dump(clean),now(),campaign_id,site_id)).rowcount
        if not changed:
            raise ValueError("Kampanya durumu değişti; yeniden yükleyin.")
    return get_campaign(site_id,campaign_id)


def _save(site_id,campaign_id,data,state):
    # Internal state/evidence is server-owned; operator updates never accept it.
    with db() as con:
        con.execute("UPDATE sem_campaigns SET data=?,state=?,updated_at=? WHERE id=? AND site_id=?",(dump(data),state,now(),campaign_id,site_id))


def _data(record):
    return {key:value for key,value in record.items() if key not in ("id","siteId","state","origin","operatorEdited","createdAt","updatedAt","missing")}


def operations(site_id,campaign):
    missing = _missing(campaign)
    if missing:
        raise ValueError("Kampanyayı tamamlayın: "+", ".join(missing))
    _clean(site_id,{key:campaign[key] for key in EDITABLE})
    customer = google.load(site_id)["config"].get("adsCustomerId")
    if not customer:
        raise ValueError("Google Ads müşteri hesabını yapılandırın.")
    root = "customers/"+customer
    budget,camp,group = root+"/campaignBudgets/-1",root+"/campaigns/-2",root+"/adGroups/-3"
    values = [
        {"campaignBudgetOperation":{"create":{"resourceName":budget,"name":campaign["remoteName"]+" budget","amountMicros":str(campaign["dailyBudgetMicros"]),"deliveryMethod":"STANDARD","explicitlyShared":False}}},
        {"campaignOperation":{"create":{"resourceName":camp,"name":campaign["remoteName"],"status":"PAUSED","advertisingChannelType":"SEARCH","campaignBudget":budget,"manualCpc":{},"containsEuPoliticalAdvertising":campaign["euPoliticalAdvertising"],"networkSettings":{"targetGoogleSearch":True,"targetSearchNetwork":False,"targetContentNetwork":False,"targetPartnerSearchNetwork":False}}}},
        {"adGroupOperation":{"create":{"resourceName":group,"name":campaign["name"][:150],"campaign":camp,"status":"PAUSED","type":"SEARCH_STANDARD","cpcBidMicros":str(campaign["cpcBidMicros"])}}},
    ]
    values.extend({"adGroupCriterionOperation":{"create":{"adGroup":group,"status":"PAUSED","keyword":{"text":keyword,"matchType":"PHRASE"}}}} for keyword in campaign["keywords"])
    values.append({"adGroupAdOperation":{"create":{"adGroup":group,"status":"PAUSED","ad":{"finalUrls":[campaign["landingUrl"]],"responsiveSearchAd":{"headlines":[{"text":text} for text in campaign["headlines"]],"descriptions":[{"text":text} for text in campaign["descriptions"]]}}}}})
    return values


def validate_campaign(site_id,campaign_id):
    original = get_campaign(site_id,campaign_id)
    if original["state"] not in ("draft","validated","validation_failed"):
        raise ValueError("Kampanya doğrulama için düzenlenebilir durumda değil.")
    google.test_ads(site_id)
    expected = google.binding(site_id)
    data = _data(original)
    prepared = operations(site_id,data)
    _verify_landing(site_id,data["landingUrl"])
    digest = hashlib.sha256(dump(prepared).encode()).hexdigest()
    with db() as con:
        changed = con.execute("UPDATE sem_campaigns SET state='validating',updated_at=? WHERE id=? AND site_id=? AND state IN ('draft','validated','validation_failed') AND data=?",(now(),campaign_id,site_id,dump(data))).rowcount
        if not changed:
            raise ValueError("Kampanya doğrulama öncesinde değişti; yeniden yükleyin.")
    try:
        google.ads_request(site_id,"mutate",{"mutateOperations":prepared,"validateOnly":True,"partialFailure":False,"responseContentType":"RESOURCE_NAME_ONLY"})
        if google.binding(site_id)!=expected:
            raise ValueError("Google bağlantısı doğrulama sırasında değişti.")
    except Exception:
        data["validation"] = {"verified":False,"checkedAt":now(),"message":"Google Ads validateOnly kontrolü tamamlanamadı; alanları ve hesap erişimini kontrol edin."}
        _save(site_id,campaign_id,data,"validation_failed")
        raise
    data["validation"] = {"verified":True,"validateOnly":True,"checkedAt":now(),"binding":expected,"payloadHash":digest,"message":"Google Ads isteği validateOnly ile doğruladı; reklam oluşturulmadı."}
    _save(site_id,campaign_id,data,"validated")
    return get_campaign(site_id,campaign_id)


def _readback(site_id,data):
    escaped = data["remoteName"].replace("\\","\\\\").replace("'","\\'")
    result = google.ads_request(site_id,"search",{"query":"SELECT campaign.id, campaign.resource_name, campaign.name, campaign.status, campaign.advertising_channel_type FROM campaign WHERE campaign.name = '"+escaped+"' LIMIT 2"})
    rows = result.get("results",[])
    if not isinstance(rows,list) or len(rows)!=1:
        raise ValueError("Uzak kampanya tek bir kayıt olarak doğrulanamadı; yeniden oluşturulmadı.")
    campaign = rows[0].get("campaign",{})
    customer = google.load(site_id)["config"].get("adsCustomerId")
    resource = campaign.get("resourceName","")
    if campaign.get("name")!=data["remoteName"] or campaign.get("status")!="PAUSED" or campaign.get("advertisingChannelType")!="SEARCH" or not re.fullmatch("customers/"+re.escape(customer or "")+r"/campaigns/\d+",resource):
        raise ValueError("Uzak kampanyanın doğru hesapta PAUSED olduğu doğrulanamadı.")
    return {"resourceName":resource,"campaignId":str(campaign["id"]),"status":"PAUSED","verified":True,"verifiedAt":now(),"spendEnabled":False}


def reconcile(site_id,campaign_id):
    record = get_campaign(site_id,campaign_id)
    if record["state"] not in ("creating","uncertain","created_unverified","paused"):
        raise ValueError("Bu kampanya için uzlaştırılacak uzak oluşturma kaydı yok.")
    data = _data(record)
    if data.get("creationBinding")!=google.binding(site_id):
        raise ValueError("Kampanyanın bağlı Google hesabı değişti; eski hesabı yeniden eşleştirin.")
    publication = _readback(site_id,data)
    data["publication"] = publication
    _save(site_id,campaign_id,data,"paused")
    return get_campaign(site_id,campaign_id)


def create_paused(site_id,campaign_id):
    original = get_campaign(site_id,campaign_id)
    if original["state"] in ("creating","uncertain","created_unverified","paused"):
        return reconcile(site_id,campaign_id)
    data = _data(original)
    expected = google.binding(site_id)
    prepared = operations(site_id,data)
    _verify_landing(site_id,data["landingUrl"])
    validation = data.get("validation",{})
    if original["state"]!="validated" or validation.get("verified") is not True or validation.get("binding")!=expected or validation.get("payloadHash")!=hashlib.sha256(dump(prepared).encode()).hexdigest():
        raise ValueError("Kampanyanın güncel Google hesabı ve alanları için validateOnly doğrulaması gerekir.")
    data["creationBinding"] = expected
    data["creationAttemptedAt"] = now()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        changed = con.execute("UPDATE sem_campaigns SET state='creating',data=?,updated_at=? WHERE id=? AND site_id=? AND state='validated' AND data=?",(dump(data),now(),campaign_id,site_id,dump(_data(original)))).rowcount
        if not changed:
            raise ValueError("Kampanya başka işlemde değişti; aynı uzak oluşturma tekrar gönderilmedi.")
    try:
        if google.binding(site_id)!=expected:
            raise ValueError("Google bağlantısı oluşturma öncesinde değişti.")
        response = google.ads_request(site_id,"mutate",{"mutateOperations":prepared,"validateOnly":False,"partialFailure":False,"responseContentType":"RESOURCE_NAME_ONLY"})
        receipts = response.get("mutateOperationResponses")
        if not isinstance(receipts,list) or not receipts:
            raise ValueError("Google Ads oluşturma makbuzu doğrulanamadı.")
    except Exception:
        data["publication"] = {"verified":False,"state":"uncertain","message":"İstek uzak hesaba ulaşmış olabilir. Yeni kampanya oluşturulmaz; mevcut adla salt okunur uzlaştırma gerekir."}
        _save(site_id,campaign_id,data,"uncertain")
        raise
    data["publication"] = {"verified":False,"state":"created_unverified","receivedAt":now()}
    _save(site_id,campaign_id,data,"created_unverified")
    return reconcile(site_id,campaign_id)


def prepare_for_site(site_id,request_id=None):
    google.site(site_id)  # Site yoksa veya erişilemiyorsa burada hata verir.
    source = _source(site_id)
    with db() as con:
        rows = con.execute("SELECT * FROM sem_campaigns WHERE site_id=? AND state IN ('draft','validating','validated','validation_failed','creating','uncertain','created_unverified','paused') ORDER BY created_at DESC",(site_id,)).fetchall()
    if any(row["state"] in ("creating","uncertain","created_unverified","paused") and json.loads(row["data"]).get("landingUrl")==source["url"] for row in rows):
        return {"siteId":site_id,"skipped":True,"reason":"Bu hedef için uzak oluşturma veya doğrulanmış PAUSED kampanya kaydı var; günlük çalışma kopya kampanya taslağı oluşturmadı.","remoteWrite":False}
    # Never rewrite operator edits, validated requests, or remotely submitted work.
    candidate = next((row for row in rows if row["origin"]=="automation" and not row["operator_edited"] and row["state"]=="draft"),None)
    if candidate:
        data = _clean(site_id,{},None)
        data["remoteName"] = data["name"][:110]+" [EZARSEO "+candidate["id"][:12]+"]"
        data["preparedAt"] = now()
        data["requestId"] = request_id
        with db() as con:
            changed = con.execute("UPDATE sem_campaigns SET data=?,updated_at=? WHERE id=? AND site_id=? AND state='draft' AND operator_edited=0 AND data=?",(dump(data),now(),candidate["id"],site_id,candidate["data"])).rowcount
        if not changed:
            return {"siteId":site_id,"skipped":True,"reason":"Taslak operatör tarafından değiştirildi; korunuyor.","remoteWrite":False}
        return {"siteId":site_id,"campaign":get_campaign(site_id,candidate["id"]),"updated":True,"remoteWrite":False}
    if len([row for row in rows if row["state"]!="paused"])>=5:
        return {"siteId":site_id,"skipped":True,"reason":"İncelenmeyi bekleyen beş SEM taslağı var.","remoteWrite":False}
    created = create_draft(site_id,{"landingUrl":source["url"]},origin="automation")
    return {"siteId":site_id,"campaign":created,"updated":False,"remoteWrite":False}


def queue_due(site_id):
    site = google.site(site_id)
    if not site.get("autopilot") or not _pages(site_id):
        return None
    day = datetime.now(ZoneInfo(site.get("timezone","Europe/Istanbul"))).date().isoformat()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        old = con.execute("SELECT ref_id FROM google_daily WHERE site_id=? AND kind='sem_plan' AND local_date=?",(site_id,day)).fetchone()
        if old:
            return {"ok":True,"duplicate":True,"requestId":old["ref_id"]}
        request_id = uuid.uuid4().hex
        con.execute("INSERT INTO google_daily VALUES(?,'sem_plan',?,?)",(site_id,day,request_id))
        con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,attempts,due_at,created_at) VALUES(?,?,'sem_plan',?,'queued',0,?,?)",(uuid.uuid4().hex,site_id,request_id,time.time(),now()))
    return {"ok":True,"duplicate":False,"requestId":request_id}
