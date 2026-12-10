"""Site-bound Google OAuth, encrypted credentials, and fixed Google API hosts."""
import base64
import hashlib
import json
import os
import re
import secrets
import time
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Body, Request
from fastapi.responses import RedirectResponse

from .db import db, dump, now
from .network import NetworkError, json_request, request as http_request
from .security import decrypt, encrypt
from .workspace import identity

router = APIRouter()
ADS_VERSION = "v26"
SCOPES = {"searchConsole":"https://www.googleapis.com/auth/webmasters.readonly","googleAds":"https://www.googleapis.com/auth/adwords"}
SECRET_FIELDS = {"clientId","clientSecret","refreshToken","adsDeveloperToken"}
PUBLIC_FIELDS = {"searchConsoleProperty","adsCustomerId","adsLoginCustomerId"}
GOOGLE_HOSTS = {"www.googleapis.com","searchconsole.googleapis.com","googleads.googleapis.com"}


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS google_integrations(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL DEFAULT '{}',secrets TEXT NOT NULL DEFAULT '{}',states TEXT NOT NULL DEFAULT '{}',updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS google_oauth_states(state_hash TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,username TEXT NOT NULL,session_hash TEXT NOT NULL,data TEXT NOT NULL,expires REAL NOT NULL);
        """)


def site(site_id):
    with db() as con:
        row = con.execute("SELECT data FROM sites WHERE id=?",(site_id,)).fetchone()
    if not row:
        raise ValueError("Web sitesi bulunamadı.")
    return {**json.loads(row["data"]),"id":site_id}


def _decode(row):
    return {"config":json.loads(row["data"]),"credentials":{key:decrypt(value) for key,value in json.loads(row["secrets"]).items()},"states":json.loads(row["states"])} if row else {"config":{},"credentials":{},"states":{}}


def load(site_id):
    site(site_id)
    with db() as con:
        return _decode(con.execute("SELECT * FROM google_integrations WHERE site_id=?",(site_id,)).fetchone())


def fingerprint(value):
    return hashlib.sha256(dump({"config":{key:item for key,item in value["config"].items() if key!="accessExpiresAt"},"credentials":{key:value["credentials"].get(key,"") for key in SECRET_FIELDS}}).encode()).hexdigest()


def binding(site_id):
    value = load(site_id)
    return hashlib.sha256((site_id+site(site_id)["url"]+fingerprint(value)).encode()).hexdigest()


def property_covers_site(property_url, site_url):
    try:
        base = urlsplit(site_url)
        if property_url.startswith("sc-domain:"):
            host = property_url[10:].lower()
            return bool(re.fullmatch(r"[a-z0-9.-]+",host) and "." in host and (base.hostname==host or base.hostname.endswith("."+host)))
        target = urlsplit(property_url)
        return target.scheme==base.scheme and target.hostname==base.hostname and target.port==base.port and not target.username and not target.password and not target.query and not target.fragment and base.path.startswith(target.path.rstrip("/"))
    except (TypeError,ValueError,AttributeError):
        return False


def _required(value,service):
    missing = [key for key in ("clientId","clientSecret","refreshToken") if not value["credentials"].get(key)]
    if service=="searchConsole" and not value["config"].get("searchConsoleProperty"):
        missing.append("searchConsoleProperty")
    if service=="googleAds" and not value["config"].get("adsCustomerId"):
        missing.append("adsCustomerId")
    return missing


def public_config(site_id):
    value = load(site_id)
    origin = os.getenv("SEO_ORIGIN","https://seo.example.test").rstrip("/")
    return {"siteId":site_id,"config":{**{key:value["config"].get(key,"") for key in PUBLIC_FIELDS},"adsApiVersion":ADS_VERSION},"configured":{key:bool(value["credentials"].get(key)) for key in SECRET_FIELDS},"states":value["states"],"setup":{"callbackUrl":origin+"/integrations/google/callback","scopes":SCOPES,"missing":{key:_required(value,key) for key in SCOPES},"guidance":["Google Cloud projesinde Search Console API ve/veya Google Ads API etkin olmalı.","OAuth istemcisinde yukarıdaki dönüş adresini kaydet; kimlik bilgilerini bu site için gir.","Search Console mülkünde erişim, Ads hesabında yetki gerekir. API erişimi Cloud projesi için ayrıca onaylanabilir.","Client Secret ve refresh token yalnızca sunucuda şifreli saklanır. Boş alan kayıtlı değeri korur.","Search Console bağlantısı salt okunur; Ads kampanyaları yalnızca duraklatılmış oluşturulur."]}}


def configure(site_id,payload):
    target = site(site_id)
    if not isinstance(payload,dict) or set(payload)-SECRET_FIELDS-PUBLIC_FIELDS-{"clearFields"}:
        raise ValueError("Bilinmeyen Google bağlantı alanı.")
    clear = payload.get("clearFields",[])
    if not isinstance(clear,list) or any(key not in SECRET_FIELDS for key in clear):
        raise ValueError("Temizlenecek gizli alanlar geçersiz.")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        old = con.execute("SELECT * FROM google_integrations WHERE site_id=?",(site_id,)).fetchone()
        value = _decode(old)
        before = fingerprint(value)
        encrypted = json.loads(old["secrets"]) if old else {}
        for key in SECRET_FIELDS:
            if key in clear:
                encrypted.pop(key,None)
                value["credentials"].pop(key,None)
            if key in payload:
                text = payload[key]
                if not isinstance(text,str) or len(text)>12000 or any(ord(c)<32 or ord(c)==127 for c in text):
                    raise ValueError("Google kimlik bilgisi geçersiz.")
                if text.strip():
                    value["credentials"][key] = text.strip()
                    encrypted[key] = encrypt(text.strip())
        for key in PUBLIC_FIELDS:
            if key not in payload:
                continue
            text = payload[key]
            if not isinstance(text,str) or len(text)>2500 or any(ord(c)<32 for c in text):
                raise ValueError("Google hesap/mülk bilgisi geçersiz.")
            text = text.strip()
            if key in ("adsCustomerId","adsLoginCustomerId"):
                text = text.replace("-","")
                if text and not re.fullmatch(r"\d{10}",text):
                    raise ValueError("Google Ads müşteri kimliği 10 rakam olmalıdır.")
            elif text and not property_covers_site(text,target["url"]):
                raise ValueError("Search Console mülkü bu web sitesini kapsamalıdır.")
            value["config"][key] = text
        if fingerprint(value)!=before:
            value["states"] = {}
            encrypted.pop("accessToken",None)
            value["config"].pop("accessExpiresAt",None)
        con.execute("INSERT INTO google_integrations(site_id,data,secrets,states,updated_at) VALUES(?,?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET data=excluded.data,secrets=excluded.secrets,states=excluded.states,updated_at=excluded.updated_at",(site_id,dump(value["config"]),dump(encrypted),dump(value["states"]),now()))
    return public_config(site_id)


def save_state(site_id,service,state,expected=None):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM google_integrations WHERE site_id=?",(site_id,)).fetchone()
        if not row or (expected and binding_from_row(site_id,row)!=expected):
            raise ValueError("Google bağlantısı işlem sırasında değişti; yeniden başlatın.")
        values = json.loads(row["states"])
        values[service] = state
        con.execute("UPDATE google_integrations SET states=?,updated_at=? WHERE site_id=?",(dump(values),now(),site_id))


def binding_from_row(site_id,row):
    # Caller already holds a write transaction. The sites row is read on that
    # same connection by its caller when a URL is mutable only without data.
    return hashlib.sha256((site_id+site(site_id)["url"]+fingerprint(_decode(row))).encode()).hexdigest()


def _tokens(site_id,payload,expected):
    try:
        response = http_request("https://oauth2.googleapis.com/token","POST",urlencode(payload).encode(),{"Content-Type":"application/x-www-form-urlencoded"},timeout=25)
        data = json.loads(response["body"])
        token = data.get("access_token")
        if not isinstance(token,str) or not token or len(token)>12000 or any(ord(c)<33 or ord(c)>126 for c in token):
            raise ValueError
        expires = int(data.get("expires_in",3600))
        if not 30<=expires<=86400:
            raise ValueError
    except (ValueError,TypeError,KeyError,NetworkError):
        raise NetworkError("Google erişim anahtarı alınamadı. OAuth iznini, istemci bilgilerini ve refresh token süresini kontrol edin.") from None
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM google_integrations WHERE site_id=?",(site_id,)).fetchone()
        if not row or binding_from_row(site_id,row)!=expected:
            raise ValueError("Google bağlantısı yenileme sırasında değişti.")
        config,stored,states = json.loads(row["data"]),json.loads(row["secrets"]),json.loads(row["states"])
        stored["accessToken"] = encrypt(token)
        if isinstance(data.get("refresh_token"),str) and data["refresh_token"]:
            if data["refresh_token"]!=decrypt(stored.get("refreshToken","")):
                states = {}
            stored["refreshToken"] = encrypt(data["refresh_token"])
        config["accessExpiresAt"] = time.time()+expires
        con.execute("UPDATE google_integrations SET data=?,secrets=?,states=?,updated_at=? WHERE site_id=?",(dump(config),dump(stored),dump(states),now(),site_id))
    return token


def access_token(site_id):
    value = load(site_id)
    if value["credentials"].get("accessToken") and value["config"].get("accessExpiresAt",0)>time.time()+60:
        return value["credentials"]["accessToken"]
    missing = [key for key in ("clientId","clientSecret","refreshToken") if not value["credentials"].get(key)]
    if missing:
        raise ValueError("Google OAuth bağlantısını tamamlayın: "+", ".join(missing))
    return _tokens(site_id,{"client_id":value["credentials"]["clientId"],"client_secret":value["credentials"]["clientSecret"],"refresh_token":value["credentials"]["refreshToken"],"grant_type":"refresh_token"},binding(site_id))


def google_json(site_id,url,payload=None,headers=None):
    parsed = urlsplit(url)
    if parsed.scheme!="https" or parsed.hostname not in GOOGLE_HOSTS or parsed.username or parsed.password or parsed.port not in (None,443):
        raise ValueError("Desteklenmeyen Google API adresi.")
    hdr = {"Authorization":"Bearer "+access_token(site_id),**(headers or {})}
    try:
        data = json_request(url,payload,hdr,timeout=45)
    except NetworkError as exc:
        status = re.search(r"HTTP\s+(\d{3})",str(exc))
        raise NetworkError("Google API isteği tamamlanamadı"+(" (HTTP "+status[1]+")" if status else "")+". Hesap erişimini, API etkinliğini ve istek alanlarını kontrol edin.") from None
    if not isinstance(data,dict) or data.get("error"):
        raise NetworkError("Google API geçerli bir sonuç döndürmedi.")
    return data


def ads_request(site_id,method,payload):
    value = load(site_id)
    missing = _required(value,"googleAds")
    if missing:
        raise ValueError("Google Ads bağlantısını tamamlayın: "+", ".join(missing))
    headers = {}
    if value["config"].get("adsLoginCustomerId"):
        headers["login-customer-id"] = value["config"]["adsLoginCustomerId"]
    if value["credentials"].get("adsDeveloperToken"):
        headers["developer-token"] = value["credentials"]["adsDeveloperToken"]
    return google_json(site_id,"https://googleads.googleapis.com/"+ADS_VERSION+"/customers/"+value["config"]["adsCustomerId"]+"/googleAds:"+method,payload,headers)


def test_ads(site_id):
    expected = binding(site_id)
    result = ads_request(site_id,"search",{"query":"SELECT customer.id, customer.descriptive_name, customer.currency_code, customer.time_zone, customer.manager, customer.test_account FROM customer LIMIT 1"})
    rows = result.get("results",[])
    current = load(site_id)
    account = rows[0].get("customer",{}) if isinstance(rows,list) and rows and isinstance(rows[0],dict) else {}
    if str(account.get("id"))!=current["config"].get("adsCustomerId") or account.get("manager") is True:
        raise ValueError("Google Ads reklamveren hesabı doğrulanamadı; yönetici hesabı yerine müşteri hesabını seçin.")
    state = {"state":"connected","verified":True,"verifiedAt":now(),"customerId":str(account["id"]),"name":str(account.get("descriptiveName",""))[:200],"currencyCode":str(account.get("currencyCode","")),"timeZone":str(account.get("timeZone","")),"testAccount":account.get("testAccount") is True}
    save_state(site_id,"googleAds",state,expected)
    return state


@router.get("/api/sites/{site_id}/integrations/google")
def get_google(site_id:str,request:Request):
    identity(request)
    return public_config(site_id)


@router.patch("/api/sites/{site_id}/integrations/google")
def patch_google(site_id:str,request:Request,payload:dict=Body(...)):
    identity(request)
    return configure(site_id,payload)


@router.post("/api/sites/{site_id}/integrations/google/test")
def test_google(site_id:str,request:Request,payload:dict=Body(...)):
    identity(request)
    service = payload.get("service")
    if set(payload)!={"service"} or service not in SCOPES:
        raise ValueError("Google bağlantı türünü seçin.")
    expected = binding(site_id)
    try:
        if service=="googleAds":
            result = test_ads(site_id)
        else:
            from .search_console import test_connection
            result = test_connection(site_id)
    except (ValueError,NetworkError):
        save_state(site_id,service,{"state":"error","verified":False,"checkedAt":now(),"message":"Erişim doğrulanamadı; bağlantı bilgilerini ve hesap yetkisini kontrol edin."},expected)
        raise
    return {"ok":True,"service":service,"connection":result}


@router.post("/api/sites/{site_id}/integrations/google/oauth/start")
def start_oauth(site_id:str,request:Request,payload:dict=Body(...)):
    username = identity(request)
    services = payload.get("services")
    if set(payload)!={"services"} or not isinstance(services,list) or not services or any(value not in SCOPES for value in services):
        raise ValueError("Bağlanacak Google servislerini seçin.")
    value = load(site_id)
    if not all(value["credentials"].get(key) for key in ("clientId","clientSecret")):
        raise ValueError("Önce bu site için OAuth Client ID ve Client Secret kaydedin.")
    session_hash = getattr(request.state,"token_hash","")
    if not session_hash:
        raise ValueError("OAuth işlemini açık yönetici oturumundan başlatın.")
    state,verifier = secrets.token_urlsafe(32),secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    callback = public_config(site_id)["setup"]["callbackUrl"]
    expires = time.time()+600
    data = {"verifier":encrypt(verifier),"services":list(dict.fromkeys(services)),"binding":binding(site_id),"callback":callback}
    with db() as con:
        con.execute("DELETE FROM google_oauth_states WHERE expires<?",(time.time(),))
        con.execute("INSERT INTO google_oauth_states VALUES(?,?,?,?,?,?)",(hashlib.sha256(state.encode()).hexdigest(),site_id,username,session_hash,dump(data),expires))
    params = {"client_id":value["credentials"]["clientId"],"redirect_uri":callback,"response_type":"code","scope":" ".join(SCOPES[key] for key in data["services"]),"access_type":"offline","prompt":"consent","include_granted_scopes":"true","state":state,"code_challenge":challenge,"code_challenge_method":"S256"}
    return {"authorizationUrl":"https://accounts.google.com/o/oauth2/v2/auth?"+urlencode(params),"expiresAt":expires}


@router.get("/integrations/google/callback")
def oauth_callback(state:str="",code:str="",error:str=""):
    if not 20<=len(state)<=200 or len(code)>12000:
        raise ValueError("Google dönüş doğrulaması geçersiz.")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM google_oauth_states WHERE state_hash=?",(hashlib.sha256(state.encode()).hexdigest(),)).fetchone()
        if not row or row["expires"]<time.time():
            raise ValueError("Google bağlantı isteği sona erdi; yeniden başlatın.")
        con.execute("DELETE FROM google_oauth_states WHERE state_hash=?",(row["state_hash"],))
        if not con.execute("SELECT 1 FROM sessions WHERE token_hash=? AND username=? AND expires>?",(row["session_hash"],row["username"],time.time())).fetchone():
            raise ValueError("Google işlemini başlatan yönetici oturumu sona erdi.")
    data,site_id = json.loads(row["data"]),row["site_id"]
    if binding(site_id)!=data["binding"]:
        raise ValueError("Site bağlantısı değişti; Google iznini yeniden başlatın.")
    if error or not code:
        raise ValueError("Google izni tamamlanmadı; bağlantıyı yeniden başlatın.")
    credentials = load(site_id)["credentials"]
    _tokens(site_id,{"client_id":credentials["clientId"],"client_secret":credentials["clientSecret"],"code":code,"grant_type":"authorization_code","redirect_uri":data["callback"],"code_verifier":decrypt(data["verifier"])},data["binding"])
    return RedirectResponse(os.getenv("SEO_ORIGIN","https://seo.example.test").rstrip("/")+"/#research",status_code=303)
