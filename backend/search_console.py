"""Actual Search Console reads; measurements never derive from local SEO plans."""
import hashlib
import json
import math
import re
import time
import uuid
from datetime import date, datetime, timedelta
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Request

from . import google_integration as google
from .db import db, dump, now
from .workspace import identity

router = APIRouter(prefix="/api")
DIMENSIONS = {"date","page","query","country","device","searchAppearance"}


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS google_sc_snapshots(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,binding TEXT NOT NULL,data TEXT NOT NULL,synced_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS google_sc_requests(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,payload TEXT NOT NULL,status TEXT NOT NULL,error TEXT,created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS google_sc_inspections(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,binding TEXT NOT NULL,data TEXT NOT NULL,checked_at TEXT NOT NULL,PRIMARY KEY(site_id,url));
        CREATE TABLE IF NOT EXISTS google_daily(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,kind TEXT NOT NULL,local_date TEXT NOT NULL,ref_id TEXT NOT NULL,PRIMARY KEY(site_id,kind,local_date));
        """)


def _own_url(site,url):
    try:
        left,right = urlsplit(site["url"]),urlsplit(url)
        return bool(right.scheme==left.scheme and right.hostname==left.hostname and right.port==left.port and not right.username and not right.password and right.path.startswith(left.path.rstrip("/")+"/"))
    except (ValueError,TypeError,AttributeError):
        return False


def test_connection(site_id):
    value,site = google.load(site_id),google.site(site_id)
    missing = google._required(value,"searchConsole")
    if missing:
        raise ValueError("Search Console bağlantısını tamamlayın: "+", ".join(missing))
    expected = google.binding(site_id)
    result = google.google_json(site_id,"https://www.googleapis.com/webmasters/v3/sites")
    entries = result.get("siteEntry",[])
    if not isinstance(entries,list):
        raise ValueError("Search Console mülk listesi doğrulanamadı.")
    matching = [entry for entry in entries if isinstance(entry,dict) and google.property_covers_site(str(entry.get("siteUrl","")),site["url"]) and entry.get("permissionLevel") in ("siteOwner","siteFullUser","siteRestrictedUser")]
    chosen = next((entry for entry in matching if entry.get("siteUrl")==value["config"]["searchConsoleProperty"]),None)
    if not chosen:
        raise ValueError("Seçili Search Console mülkünde bu hesap için okuma yetkisi doğrulanamadı.")
    state = {"state":"connected","verified":True,"verifiedAt":now(),"property":chosen["siteUrl"],"permissionLevel":chosen["permissionLevel"],"properties":[{"siteUrl":entry["siteUrl"],"permissionLevel":entry["permissionLevel"]} for entry in matching[:50]]}
    google.save_state(site_id,"searchConsole",state,expected)
    return state


def _payload(payload):
    if not isinstance(payload,dict) or set(payload)-{"startDate","endDate","dimensions"}:
        raise ValueError("Search Console tarih veya boyut alanı geçersiz.")
    end_default = datetime.now(ZoneInfo("America/Los_Angeles")).date()-timedelta(days=3)
    try:
        end = date.fromisoformat(payload.get("endDate",end_default.isoformat()))
        start = date.fromisoformat(payload.get("startDate",(end-timedelta(days=27)).isoformat()))
    except (ValueError,TypeError):
        raise ValueError("Tarih YYYY-MM-DD biçiminde olmalıdır.") from None
    if start>end or (end-start).days>90 or end>datetime.now(ZoneInfo("America/Los_Angeles")).date():
        raise ValueError("Search Console için en fazla 91 günlük geçmiş tarih aralığı seçin.")
    dimensions = payload.get("dimensions",["date","page"])
    if not isinstance(dimensions,list) or not 1<=len(dimensions)<=4 or (len(dimensions)==4 and "page" not in dimensions) or any(not isinstance(key,str) or key not in DIMENSIONS for key in dimensions) or len(set(dimensions))!=len(dimensions):
        raise ValueError("Sayfa dahil en fazla dört geçerli Search Console boyutu seçin.")
    # Exact page identity is retained even if the operator chooses query/device.
    if "page" not in dimensions:
        dimensions = dimensions+["page"]
    return {"startDate":start.isoformat(),"endDate":end.isoformat(),"dimensions":dimensions}


def _metric(row):
    result = {}
    for key in ("clicks","impressions","ctr","position"):
        value = row.get(key)
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0 or (key=="ctr" and value>1):
            raise ValueError("Search Console ölçüm değeri doğrulanamadı.")
        result[key] = value
    return result


def sync(site_id,payload=None):
    params = _payload(payload or {})
    test_connection(site_id)
    value,site,expected = google.load(site_id),google.site(site_id),google.binding(site_id)
    property_url = value["config"]["searchConsoleProperty"]
    endpoint = "https://www.googleapis.com/webmasters/v3/sites/"+quote(property_url,safe="")+"/searchAnalytics/query"
    prefix = site["url"].rstrip("/")+"/"
    filters = [{"groupType":"and","filters":[{"dimension":"page","operator":"includingRegex","expression":"^"+re.escape(prefix)}]}]
    query = {**params,"dataState":"final","type":"web","dimensionFilterGroups":filters,"rowLimit":1000,"startRow":0}
    rows,truncated = [],False
    for page in range(10):
        result = google.google_json(site_id,endpoint,{**query,"startRow":page*1000})
        batch = result.get("rows",[])
        if not isinstance(batch,list) or len(batch)>1000:
            raise ValueError("Search Console satırları doğrulanamadı.")
        for row in batch:
            keys = row.get("keys") if isinstance(row,dict) else None
            if not isinstance(keys,list) or len(keys)!=len(params["dimensions"]) or any(not isinstance(key,str) or len(key)>2500 for key in keys):
                raise ValueError("Search Console boyutları doğrulanamadı.")
            values = dict(zip(params["dimensions"],keys))
            if not _own_url(site,values["page"]):
                raise ValueError("Search Console başka siteye ait bir URL döndürdü; ölçümler kaydedilmedi.")
            rows.append({"keys":keys,"dimensions":values,**_metric(row)})
        if len(batch)<1000:
            break
        if page==9:
            truncated = True
    totals_result = google.google_json(site_id,endpoint,{"startDate":params["startDate"],"endDate":params["endDate"],"dataState":"final","type":"web","dimensionFilterGroups":filters,"dimensions":[],"rowLimit":1})
    total_rows = totals_result.get("rows",[])
    if not isinstance(total_rows,list) or len(total_rows)>1:
        raise ValueError("Search Console toplamları doğrulanamadı.")
    totals = _metric(total_rows[0]) if total_rows else {"clicks":0,"impressions":0,"ctr":None,"position":None}
    data = {"state":"synced","source":"google_search_console_api","property":property_url,"range":{"startDate":params["startDate"],"endDate":params["endDate"]},"dimensions":params["dimensions"],"rows":rows,"totals":totals,"rowCount":len(rows),"truncated":truncated,"aggregationType":totals_result.get("responseAggregationType","auto"),"dateTimezone":"America/Los_Angeles","dataState":"final","syncedAt":now(),"limitations":["Search Console API en çok öne çıkan satırları döndürür; bütün arama sorgularını garanti etmez.","Tarih günleri Google'ın Pasifik saat dilimindedir. Varsayılan son tarih veri gecikmesi için üç gün geridedir.","Veriler yalnızca bu sitenin sayfa adresleriyle filtrelenmiştir."]}
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM google_integrations WHERE site_id=?",(site_id,)).fetchone()
        if not row or google.binding_from_row(site_id,row)!=expected:
            raise ValueError("Google bağlantısı ölçüm sırasında değişti; sonuç kaydedilmedi.")
        con.execute("INSERT INTO google_sc_snapshots VALUES(?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET binding=excluded.binding,data=excluded.data,synced_at=excluded.synced_at",(site_id,expected,dump(data),now()))
    # Keep actual dated observations after the latest-only snapshot commits.
    # This module checks the same binding again before writing its own history.
    from . import performance
    performance.capture_search_console(site_id,expected,data)
    return data


def summary(site_id):
    config = google.public_config(site_id)
    with db() as con:
        row = con.execute("SELECT * FROM google_sc_snapshots WHERE site_id=?",(site_id,)).fetchone()
        jobs = [dict(item) for item in con.execute("SELECT id,status,error,created_at FROM google_sc_requests WHERE site_id=? ORDER BY created_at DESC LIMIT 5",(site_id,))]
    stale = bool(row and row["binding"]!=google.binding(site_id))
    return {"siteId":site_id,"connection":config["states"].get("searchConsole",{"state":"not_configured","verified":False}),"missing":config["setup"]["missing"]["searchConsole"],"data":json.loads(row["data"]) if row and not stale else None,"staleConfiguration":stale,"requests":jobs}


def queue_sync(site_id,payload=None,*,daily=False):
    params = _payload(payload or {})
    config = google.public_config(site_id)
    if config["setup"]["missing"]["searchConsole"]:
        raise ValueError("Search Console erişimi ve mülkünü yapılandırın.")
    local_day = datetime.now(ZoneInfo(google.site(site_id).get("timezone","Europe/Istanbul"))).date().isoformat()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        if daily:
            done = con.execute("SELECT ref_id FROM google_daily WHERE site_id=? AND kind='search_console' AND local_date=?",(site_id,local_day)).fetchone()
            if done:
                return {"ok":True,"requestId":done["ref_id"],"duplicate":True}
        existing = con.execute("SELECT id FROM google_sc_requests WHERE site_id=? AND payload=? AND status IN ('queued','running') LIMIT 1",(site_id,dump(params))).fetchone()
        request_id = existing["id"] if existing else uuid.uuid4().hex
        if not existing:
            con.execute("INSERT INTO google_sc_requests VALUES(?,?,?,'queued',NULL,?)",(request_id,site_id,dump(params),now()))
            con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,attempts,due_at,created_at) VALUES(?,?,'search_console',?,'queued',0,?,?)",(uuid.uuid4().hex,site_id,request_id,time.time(),now()))
        if daily:
            con.execute("INSERT INTO google_daily VALUES(?,'search_console',?,?)",(site_id,local_day,request_id))
    return {"ok":True,"requestId":request_id,"duplicate":bool(existing)}


def queue_due(site_id):
    if google.public_config(site_id)["setup"]["missing"]["searchConsole"]:
        return None
    return queue_sync(site_id,daily=True)


def run_for_site(site_id,request_id=None):
    payload = {}
    if request_id and request_id!=site_id:
        with db() as con:
            row = con.execute("SELECT * FROM google_sc_requests WHERE id=? AND site_id=?",(request_id,site_id)).fetchone()
            if not row:
                raise ValueError("Bu siteye ait Search Console işi bulunamadı.")
            payload = json.loads(row["payload"])
            con.execute("UPDATE google_sc_requests SET status='running',error=NULL WHERE id=?",(request_id,))
    try:
        result = sync(site_id,payload)
    except Exception:
        if request_id and request_id!=site_id:
            with db() as con:
                con.execute("UPDATE google_sc_requests SET status='failed',error=? WHERE id=? AND site_id=?",("Search Console senkronizasyonu tamamlanamadı; erişimi ve mülkü kontrol edin.",request_id,site_id))
        raise
    if request_id and request_id!=site_id:
        with db() as con:
            con.execute("UPDATE google_sc_requests SET status='completed',error=NULL WHERE id=? AND site_id=?",(request_id,site_id))
    return result


@router.get("/sites/{site_id}/search-console")
def get_console(site_id:str,request:Request):
    identity(request)
    return summary(site_id)


@router.post("/sites/{site_id}/search-console/sync",status_code=202)
def post_sync(site_id:str,request:Request,payload:dict=Body(default={})):
    identity(request)
    return queue_sync(site_id,payload)


@router.post("/sites/{site_id}/search-console/inspect")
def inspect_url(site_id:str,request:Request,payload:dict=Body(...)):
    identity(request)
    site = google.site(site_id)
    if set(payload)!={"url"} or not isinstance(payload["url"],str) or not _own_url(site,payload["url"]):
        raise ValueError("Yalnızca bu sitenin URL'si incelenebilir.")
    test_connection(site_id)
    expected = google.binding(site_id)
    property_url = google.load(site_id)["config"]["searchConsoleProperty"]
    result = google.google_json(site_id,"https://searchconsole.googleapis.com/v1/urlInspection/index:inspect",{"inspectionUrl":payload["url"],"siteUrl":property_url,"languageCode":"tr-TR"})
    inspection = result.get("inspectionResult")
    if not isinstance(inspection,dict) or len(dump(inspection))>250000:
        raise ValueError("Google indeks incelemesi doğrulanamadı.")
    if google.binding(site_id)!=expected:
        raise ValueError("Google bağlantısı inceleme sırasında değişti.")
    with db() as con:
        con.execute("INSERT INTO google_sc_inspections VALUES(?,?,?,?,?) ON CONFLICT(site_id,url) DO UPDATE SET binding=excluded.binding,data=excluded.data,checked_at=excluded.checked_at",(site_id,payload["url"],expected,dump(inspection),now()))
    return {"siteId":site_id,"url":payload["url"],"checkedAt":now(),"indexedVersionOnly":True,"liveTest":False,"inspection":inspection}
