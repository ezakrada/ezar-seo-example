"""EZAR.TR SEO Center API. Run one worker: uvicorn backend.app:app --host 127.0.0.1 --port 18614."""
import json
import io
import logging
import os
import re
import secrets
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import engine, providers, workspace, setup, optimization_jobs, technical_router, visibility_router, google_integration, search_console, sem_router, service_areas, autonomy_router, project_data_router, performance_router, strategy_router, ai_discovery, ai_discovery_router, commerce_router, client_report, client_report_router
from .commerce import store as commerce_store
from .db import activity, db, dump, init_db, now, site_record
from .client_ip import client_address, trusted_networks
from .network import NetworkError, json_request, validate_url
from .security import cipher, decrypt, encrypt, password_hash, token_hash, verify_password

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = Path(os.getenv("SEO_FRONTEND_DIR",str(ROOT/"frontend"/"dist"))).resolve()
EXAMPLE = os.getenv("SEO_EXAMPLE_MODE", "1") == "1"
SECURE = os.getenv("SEO_COOKIE_SECURE", "0" if EXAMPLE else "1") == "1"
COOKIE = "__Host-ezar_session" if SECURE else "ezar_session"
ORIGIN = os.getenv("SEO_ORIGIN", "http://127.0.0.1:18614" if EXAMPLE else "https://seo.example.test").rstrip("/")
logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app):
    init_db()
    trusted_networks()  # Hatalı SEO_TRUSTED_PROXIES değerini açılışta yakala.
    optimization_jobs.init_schema()
    commerce_store.init_schema()
    client_report.init_schema()
    if EXAMPLE:
        os.environ.setdefault("SEO_COOKIE_SECURE", "0")
    cipher()
    user = os.getenv("SEO_ADMIN_USER","ezar")
    password = os.getenv("SEO_ADMIN_PASSWORD", "ezar-demo-password-2026" if EXAMPLE else "")
    with db() as con:
        if not con.execute("SELECT 1 FROM users LIMIT 1").fetchone():
            if len(password) < 14:
                raise RuntimeError("İlk kurulum için en az 14 karakterlik SEO_ADMIN_PASSWORD gereklidir.")
            con.execute("INSERT INTO users(username,password_hash) VALUES(?,?)",(user,password_hash(password)))
    if EXAMPLE:
        from .demo import seed_demo
        seed_demo()
    thread = None if EXAMPLE or os.getenv("SEO_DISABLE_WORKER")=="1" else engine.start_worker()
    yield
    engine.stop_event.set()
    if thread:
        thread.join(timeout=3)


app = FastAPI(title="EZAR.TR SEO Paneli",version="1.0.0",lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
app.include_router(providers.router)
app.include_router(workspace.router)
app.include_router(technical_router.router)
app.include_router(visibility_router.router)
app.include_router(google_integration.router)
app.include_router(search_console.router)
app.include_router(sem_router.router)
app.include_router(service_areas.router)
app.include_router(autonomy_router.router)
app.include_router(project_data_router.router)
app.include_router(performance_router.router)
app.include_router(performance_router.public_router)
app.include_router(strategy_router.router)
app.include_router(ai_discovery_router.router)
app.include_router(commerce_router.router)
app.include_router(commerce_router.public_router)
app.include_router(client_report_router.router)


@app.middleware("http")
async def security_middleware(request: Request, call_next):
    path = request.url.path
    if EXAMPLE and path.startswith("/api/") and request.method not in ("GET", "HEAD", "OPTIONS") and not path.startswith("/api/auth/"):
        local_collection = request.method == "POST" and path in ("/api/sites", "/api/contents")
        local_record = request.method in ("PUT", "PATCH", "DELETE") and bool(re.fullmatch(r"/api/(sites|contents)/[^/]+", path))
        local_settings = request.method == "PUT" and path == "/api/settings"
        local_editorial = request.method == "POST" and bool(re.fullmatch(r"/api/contents/[^/]+/(approve|schedule)", path))
        # Örnek kipte e-ticaret eşitlemesi kurgusal kataloğu okur; pazaryeri önizlemesi yereldir. Dış servise gidilmez.
        local_commerce = bool(re.fullmatch(r"/api/sites/[^/]+/commerce/(connection|sync|marketplace/(rules|preview|validate))", path)) and request.method in ("PUT", "DELETE", "POST")
        local_report = request.method == "PUT" and bool(re.fullmatch(r"/api/reports/branding|/api/sites/[^/]+/reports/settings", path))
        if not (local_collection or local_record or local_settings or local_editorial or local_commerce or local_report):
            return JSONResponse({"detail": "Bu örnekte dış bağlantı, araştırma ve yayın işlemleri kapalıdır. Yerel taslakları düzenleyebilirsiniz."}, status_code=409)
    protected = path.startswith("/api/") or path.startswith("/downloads/")
    public = path in ("/api/auth/login","/api/health")
    public_collector = bool(re.fullmatch(r'/public/performance/[A-Za-z0-9_-]{1,100}/events',path)) and request.method in ('POST','OPTIONS')
    if request.method not in ("GET","HEAD","OPTIONS"):
        incoming = request.headers.get("origin")
        # Origin is mandatory for browser state mutations; CLI and integrations cannot
        # bypass this with a missing Origin. Connected sites authenticate to adapters.
        if incoming != ORIGIN and not public_collector:
            return JSONResponse({"detail":"İstek kaynağı doğrulanamadı."},status_code=403)
        if request.method in ("POST","PUT","PATCH") and not public_collector and "application/json" not in request.headers.get("content-type", "").lower():
            return JSONResponse({"detail":"JSON içerik türü gereklidir."},status_code=415)
    if protected and not public:
        token = request.cookies.get(COOKIE,"")
        if not token or len(token)>256:
            return JSONResponse({"detail":"Oturum açmanız gerekiyor."},status_code=401)
        with db() as con:
            row = con.execute("SELECT username FROM sessions WHERE token_hash=? AND expires>?",(token_hash(token),time.time())).fetchone()
        if not row:
            return JSONResponse({"detail":"Oturum süresi doldu. Tekrar giriş yapın."},status_code=401)
        request.state.username = row["username"]
        request.state.token_hash = token_hash(token)
    if request.method in ("POST","PUT","PATCH"):
        length = request.headers.get("content-length", "0")
        try:
            if int(length)>(4096 if public_collector else 400000):
                return JSONResponse({"detail":"İstek boyutu çok büyük."},status_code=413)
        except ValueError:
            return JSONResponse({"detail":"Geçersiz istek boyutu."},status_code=400)
        incoming_body = bytearray()
        async for chunk in request.stream():
            incoming_body.extend(chunk)
            if len(incoming_body)>(4096 if public_collector else 400000):
                return JSONResponse({"detail":"İstek boyutu çok büyük."},status_code=413)
        request._body = bytes(incoming_body)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; img-src 'self' https: data: blob:; connect-src 'self'; worker-src 'self' blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
    if protected:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(ValueError)
async def handle_value_error(request,exc):
    return JSONResponse({"detail":str(exc)},status_code=400)


@app.exception_handler(Exception)
async def handle_error(request,exc):
    logging.getLogger("seo.api").exception("request_failed path=%s",request.url.path)
    return JSONResponse({"detail":"İşlem tamamlanamadı. Lütfen servis günlüklerini kontrol edin."},status_code=500)


@app.get("/api/health")
def health():
    return {"ok":True,"service":"ezar-seo","version":"1.0.0"}


class Login(BaseModel):
    username: str = Field(min_length=1,max_length=100)
    password: str = Field(min_length=1,max_length=200)


@app.post("/api/auth/login")
def login(payload:Login,request:Request):
    address = client_address(request)
    stamp = time.time()
    with db() as con:
        con.execute("DELETE FROM login_attempts WHERE attempted<?",(stamp-900,))
        con.execute("DELETE FROM sessions WHERE expires<?",(stamp,))
        count = con.execute("SELECT count(*) FROM login_attempts WHERE address=? AND attempted>?",(address,stamp-900)).fetchone()[0]
        if count>=8:
            raise HTTPException(429,"Çok fazla giriş denemesi. 15 dakika sonra tekrar deneyin.")
        con.execute("INSERT INTO login_attempts(address,attempted) VALUES(?,?)",(address,stamp))
        row = con.execute("SELECT password_hash FROM users WHERE username=?",(payload.username,)).fetchone()
    dummy = "scrypt$MDAwMDAwMDAwMDAwMDAwMA==$MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="
    valid = verify_password(payload.password,row["password_hash"] if row else dummy)
    if not row or not valid:
        raise HTTPException(401,"Kullanıcı adı veya parola hatalı.")
    token = secrets.token_urlsafe(48)
    with db() as con:
        con.execute("INSERT INTO sessions(token_hash,username,expires) VALUES(?,?,?)",(token_hash(token),payload.username,stamp+43200))
        con.execute("DELETE FROM login_attempts WHERE address=?",(address,))
    response = JSONResponse({"user":{"username":payload.username}})
    response.set_cookie(COOKIE,token,max_age=43200,secure=SECURE,httponly=True,samesite="strict",path="/")
    return response


@app.get("/api/auth/me")
def me(request:Request):
    return {"user":{"username":request.state.username}}


@app.post("/api/auth/logout")
def logout(request:Request):
    with db() as con:
        con.execute("DELETE FROM sessions WHERE token_hash=?",(request.state.token_hash,))
    response = JSONResponse({"ok":True})
    response.delete_cookie(COOKIE,path="/",secure=SECURE,httponly=True,samesite="strict")
    return response


class ChangePassword(BaseModel):
    currentPassword:str = Field(min_length=1,max_length=200)
    newPassword:str = Field(min_length=14,max_length=200)


@app.post("/api/auth/password")
def change_password(payload:ChangePassword,request:Request):
    with db() as con:
        row = con.execute("SELECT password_hash FROM users WHERE username=?",(request.state.username,)).fetchone()
        if not verify_password(payload.currentPassword,row["password_hash"]):
            raise HTTPException(403,"Mevcut parola hatalı.")
        con.execute("UPDATE users SET password_hash=? WHERE username=?",(password_hash(payload.newPassword),request.state.username))
        con.execute("DELETE FROM sessions WHERE username=? AND token_hash!=?",(request.state.username,request.state.token_hash))
    return {"ok":True,"message":"Parola değiştirildi; diğer oturumlar kapatıldı."}


def clean_site(payload,existing=None):
    allowed = {"name","url","platform","industry","description","locations","keywords","competitors","connectionType","connectorUrl","secret","wpUser","wpPassword","ikasClientId","ikasClientSecret","ikasMcpToken","ikasAuthMode","ikasStorefrontId","autopilot","monitorEnabled","scanIntervalMinutes","publishMode","dailyLimit","runHour","runHours","timezone","aiRouting"}
    unexpected = set(payload)-allowed
    if unexpected:
        # ID/status/read-only fields included by complete UI forms are ignored.
        payload = {k:v for k,v in payload.items() if k in allowed}
    default = {"name":"","url":"","platform":"custom","industry":"","description":"","locations":[],"keywords":[],"competitors":[],"connectionType":"readonly","connectorUrl":"","wpUser":"","autopilot":True,"monitorEnabled":True,"scanIntervalMinutes":60,"lastMonitorAt":None,"publishMode":"auto","dailyLimit":3,"runHour":9,"timezone":"Europe/Istanbul","status":"pending","lastScan":None,"healthScore":None}
    default["ikasStorefrontId"] = ""
    default["ikasAuthMode"] = "oauth"
    result = {**default,**(existing or {}),**{k:v for k,v in payload.items() if k not in ("secret","wpPassword","ikasClientId","ikasClientSecret","ikasMcpToken")}}
    result.pop("_secrets",None)
    result.pop("id",None)
    result.pop("createdAt",None)
    result.pop("ikasCredentialsConfigured",None)
    result["aiRouting"] = providers.validate_routes(result.get("aiRouting",{}))
    for key,limit in (("name",120),("url",2000),("industry",200),("description",5000),("connectorUrl",2000),("wpUser",120),("ikasStorefrontId",200),("ikasAuthMode",20)):
        if not isinstance(result[key],str) or len(result[key])>limit:
            raise ValueError(f"{key} alanı geçerli metin olmalıdır (en çok {limit} karakter).")
        result[key] = result[key].strip()
    validate_url(result["url"])
    result["url"] = result["url"].rstrip("/")
    if not result["name"]:
        result["name"] = urlsplit(result["url"]).hostname[:120]
    if result["platform"] not in ("php","wordpress","node","react","static","custom","ikas"):
        raise ValueError("Geçersiz site platformu.")
    if result["connectionType"] not in ("connector","wordpress","readonly","ikas"):
        raise ValueError("Geçersiz bağlantı türü.")
    if result["ikasAuthMode"] not in ("oauth","mcp"):
        raise ValueError("İkas kimlik yöntemi oauth veya mcp olmalıdır.")
    if result["publishMode"] not in ("review","auto"):
        raise ValueError("Geçersiz yayın modu.")
    if not isinstance(result["autopilot"],bool) or not isinstance(result["monitorEnabled"],bool):
        raise ValueError("Otomatik çalışma ve izleme alanları doğru/yanlış olmalıdır.")
    for key,minimum,maximum in (("dailyLimit",1,5),("runHour",0,23),("scanIntervalMinutes",15,1440)):
        if isinstance(result[key],bool) or not isinstance(result[key],int) or not minimum<=result[key]<=maximum:
            raise ValueError(f"{key}, {minimum}–{maximum} arasında olmalıdır.")
    if "runHours" in payload:
        hours = payload["runHours"]
    elif existing:
        hours = [result["runHour"]] if "runHour" in payload and payload["runHour"]!=existing.get("runHour",9) else existing.get("runHours",[existing.get("runHour",9)])
    else:
        hours = [result["runHour"]] if "runHour" in payload else [9,13,19]
    if not isinstance(hours,list) or not 1<=len(hours)<=3 or any(type(hour) is not int or not 0<=hour<=23 for hour in hours) or len(set(hours))!=len(hours):
        raise ValueError("Günde 1–3 farklı çalışma saati seçin (0–23).")
    result["runHours"] = sorted(hours)
    result["runHour"] = min(hours)
    try:
        ZoneInfo(result["timezone"])
    except (ZoneInfoNotFoundError,TypeError):
        raise ValueError("Geçerli bir saat dilimi girin (ör. Europe/Istanbul).")
    for key in ("locations","keywords","competitors"):
        value = result[key]
        if isinstance(value,str):
            value = re.split(r"[,\n]+",value)
        if not isinstance(value,list) or len(value)>100 or any(not isinstance(x,str) or len(x)>2000 for x in value):
            raise ValueError(f"{key} en fazla 100 metinden oluşan liste olmalıdır.")
        result[key] = list(dict.fromkeys(x.strip() for x in value if x.strip()))
    for competitor in result["competitors"]:
        validate_url(competitor)
    if result["connectorUrl"]:
        validate_url(result["connectorUrl"],require_https=True)
        if urlsplit(result["connectorUrl"]).hostname != urlsplit(result["url"]).hostname:
            raise ValueError("Connector URL, eklenen siteyle aynı sunucu adına ait olmalıdır.")
    if result["connectionType"] == "wordpress":
        validate_url(result["url"],require_https=True)
    if result["connectionType"] == "ikas":
        validate_url(result["url"],require_https=True)
        if result["platform"] != "ikas" or urlsplit(result["url"]).path not in ("","/") or urlsplit(result["url"]).query or urlsplit(result["url"]).fragment:
            raise ValueError("ikas bağlantısı için ikas altyapısı ve mağazanın kök HTTPS adresi gerekir.")
        # The real FILE API accepts .txt, .html, .js and .json, while .xml is
        # rejected. URL-only text sitemaps are a standard supported format.
        result.setdefault("ikasSitemapFormat","text")
    if result["ikasStorefrontId"] and not re.fullmatch(r"[A-Za-z0-9_-]{1,200}",result["ikasStorefrontId"]):
        raise ValueError("ikas mağaza kimliği geçersiz.")
    secret_values = {}
    for key in ("secret","wpPassword","ikasClientId","ikasClientSecret","ikasMcpToken"):
        if key in ("ikasClientId","ikasClientSecret","ikasMcpToken") and key in payload:
            if not isinstance(payload[key],str):
                raise ValueError("ikas kimlik bilgileri metin olmalıdır.")
            payload[key] = payload[key].strip()
        if key in payload and payload[key]:
            if not isinstance(payload[key],str) or len(payload[key])>1000:
                raise ValueError("Bağlantı anahtarı geçerli metin olmalıdır.")
            if key=="secret" and len(payload[key])<32:
                raise ValueError("Connector anahtarı en az 32 karakter olmalıdır.")
            if key=="ikasMcpToken" and (not payload[key].startswith("mcp_") or len(payload[key])<16 or re.search(r"[\s\x00-\x1f\x7f]",payload[key])):
                raise ValueError("İkas MCP token alanına mcp_ ile başlayan ham tokenı girin; başlık veya yapılandırma metni eklemeyin.")
            secret_values[key] = encrypt(payload[key])
    return result,secret_values


@app.get("/api/sites")
def get_sites():
    with db() as con:
        return {"sites":[site_record(r) for r in con.execute("SELECT * FROM sites ORDER BY created_at DESC")]}


@app.post("/api/sites",status_code=201)
def add_site(payload:dict=Body(...)):
    discover = payload.get("discoverOnCreate",True)
    if not isinstance(discover,bool):
        raise ValueError("discoverOnCreate doğru/yanlış olmalıdır.")
    data,secrets_data = clean_site(payload)
    site_id = engine.ident()
    with db() as con:
        if any(json.loads(r["data"])["url"]==data["url"] for r in con.execute("SELECT data FROM sites")):
            raise HTTPException(409,"Bu site zaten eklenmiş.")
        con.execute("INSERT INTO sites(id,data,secrets,created_at) VALUES(?,?,?,?)",(site_id,dump(data),dump(secrets_data),now()))
    activity(site_id,"Site merkeze eklendi",data["name"],"success")
    run_id = engine.new_run(site_id,"discovery") if discover else None
    result = engine.get_site(site_id)
    if run_id:
        result["discoveryRunId"] = run_id
    return result


@app.get("/api/sites/{site_id}")
def get_site(site_id:str):
    try:
        return engine.get_site(site_id)
    except ValueError:
        raise HTTPException(404,"Site bulunamadı.")


@app.patch("/api/sites/{site_id}")
def patch_site(site_id:str,payload:dict=Body(...)):
    old = engine.get_site(site_id)
    data,new_secrets = clean_site(payload,old)
    # A manual edit relinquishes automatic ownership, including an explicit clear.
    owned = dict(data.get("autoProfileFields",{}))
    overrides = set(data.get("manualProfileFields",[]))
    for key in ("name","description","industry","keywords","locations"):
        if key in payload and data.get(key) != old.get(key):
            owned.pop(key,None)
            overrides.add(key)
    data["autoProfileFields"] = owned
    data["manualProfileFields"] = sorted(overrides)
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT 1 FROM jobs WHERE site_id=? AND status='running'",(site_id,)).fetchone():
            raise HTTPException(409,"Sitenin çalışan işlemi var. Ayarları işlem tamamlanınca değiştirin.")
        if old["url"].rstrip("/") != data["url"].rstrip("/"):
            has_data = any(con.execute("SELECT 1 FROM "+table+" WHERE site_id=? LIMIT 1",(site_id,)).fetchone() for table in ("inventory","contents","runs"))
            if has_data:
                raise HTTPException(409,"Bu sitenin öğrenilmiş kayıtları var. Verilerin karışmaması için farklı adresi yeni site olarak ekleyin.")
        row = con.execute("SELECT secrets FROM sites WHERE id=?",(site_id,)).fetchone()
        sec = json.loads(row["secrets"])
        connection_changed = any(old.get(key,"") != data.get(key,"") for key in ("url","connectionType","connectorUrl","wpUser","ikasStorefrontId","ikasAuthMode"))
        credentials_changed = any(decrypt(sec.get(key,"")) != decrypt(new_secrets[key]) for key in new_secrets)
        # Changing hosts invalidates credentials and connection trust.
        if urlsplit(old["url"]).hostname != urlsplit(data["url"]).hostname:
            sec = {}
            data["status"] = "pending"
        if connection_changed or credentials_changed:
            data.update(status="pending",lastConnection=None,connectionError=None)
            data.pop("ikasConnection",None)
            data["ikasPublication"] = {"state":"not_tested","verified":False}
            # A queued probe must never run against replacement credentials.
            con.execute("UPDATE jobs SET status='failed',last_error=? WHERE site_id=? AND kind='ikas_probe' AND status='queued'",("Bağlantı ayarları değişti; dosya testini yeniden başlatın.",site_id))
        sec.update(new_secrets)
        con.execute("UPDATE sites SET data=?,secrets=? WHERE id=?",(dump(data),dump(sec),site_id))
    activity(site_id,"Site ayarları güncellendi",data["name"])
    return engine.get_site(site_id)


@app.delete("/api/sites/{site_id}")
def delete_site(site_id:str):
    engine.get_site(site_id)
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute("SELECT 1 FROM jobs WHERE site_id=? AND status='running'",(site_id,)).fetchone():
            raise HTTPException(409,"Sitenin çalışan işlemi var. İşlem tamamlanınca tekrar deneyin.")
        con.execute("DELETE FROM sites WHERE id=?",(site_id,))
    return {"ok":True,"message":"Site ve merkeze ait kayıtları kaldırıldı; hedef siteye dokunulmadı."}


@app.get("/api/sites/{site_id}/inventory")
def get_inventory(site_id:str):
    engine.get_site(site_id)
    result = engine.inventory(site_id)
    return {"items":result,"count":len(result)}


@app.post("/api/sites/{site_id}/connect")
def connect_site(site_id:str):
    return engine.test_connection(site_id)


@app.get("/api/sites/{site_id}/ikas/probe")
def get_ikas_probe(site_id:str):
    site = engine.get_site(site_id)
    return site.get("ikasPublication",{"state":"not_tested","verified":False})


@app.post("/api/sites/{site_id}/ikas/probe",status_code=202)
def start_ikas_probe(site_id:str):
    from . import ikas
    site = engine.get_site(site_id,True)
    if site["connectionType"] != "ikas" or not ikas.connection_ready(site):
        raise HTTPException(409,"Önce ikas bağlantı bilgilerini kaydedip API erişimini doğrulayın.")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        existing = con.execute("SELECT id,status FROM jobs WHERE kind='ikas_probe' AND ref_id=?",(site_id,)).fetchone()
        if existing and existing["status"] in ("queued","running"):
            return {"ok":True,"runId":existing["id"],"jobId":existing["id"],"alreadyQueued":True}
        if con.execute("SELECT 1 FROM jobs WHERE site_id=? AND status='running'",(site_id,)).fetchone():
            raise HTTPException(409,"Sitenin çalışan işlemi var. Tamamlanınca dosya testini başlatın.")
        # Re-read configuration under the write lock to avoid racing a settings edit.
        row = con.execute("SELECT data,secrets FROM sites WHERE id=?",(site_id,)).fetchone()
        current = {**json.loads(row["data"]),"id":site_id,"_secrets":{k:decrypt(v) for k,v in json.loads(row["secrets"]).items()}}
        if not ikas.connection_ready(current):
            raise HTTPException(409,"Bağlantı ayarları değişmiş; API erişimini yeniden doğrulayın.")
        data = json.loads(row["data"])
        data["ikasPublication"] = {**data.get("ikasPublication",{}),"state":"queued","verified":False,"lastError":None,"queuedAt":now()}
        con.execute("UPDATE sites SET data=? WHERE id=?",(dump(data),site_id))
        job_id = existing["id"] if existing else engine.ident()
        con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,attempts,due_at,created_at) VALUES(?,?,'ikas_probe',?,'queued',0,?,?) ON CONFLICT(kind,ref_id) DO UPDATE SET status='queued',attempts=0,due_at=excluded.due_at,last_error=NULL",(job_id,site_id,site_id,time.time(),now()))
    activity(site_id,"ikas HTML dosya testi başlatıldı","Yalnız ayrı bir noindex test dosyası oluşturulup güncellenir.")
    return {"ok":True,"runId":job_id,"jobId":job_id}


@app.get("/api/sites/{site_id}/setup-plan")
def site_setup_plan(site_id:str,platform:str|None=None):
    try:
        return setup.setup_plan(site_id,platform)
    except LookupError:
        raise HTTPException(404,"Site bulunamadı.")


@app.post("/api/sites/{site_id}/connector-kit")
def connector_kit(site_id:str,payload:dict=Body(default={}),platform:str|None=None):
    try:
        plan = setup.setup_plan(site_id,platform or payload.get("platform"))
    except LookupError:
        raise HTTPException(404,"Site bulunamadı.")
    if not plan["packageAvailable"]:
        reason = "ikas mağazasına PHP/Node ZIP yüklenmez. Bağlantı sihirbazında özel uygulama bilgilerini girin; API erişimi ve noindex FILE yayını ayrı doğrulanır." if plan["platform"]=="ikas" else "WordPress için paket kurulmaz. Kurulum planındaki yerleşik REST API ve uygulama parolası adımlarını izleyin."
        raise HTTPException(409,reason)
    site = engine.get_site(site_id,True)
    secret = site.get("_secrets",{}).get("secret")
    if not secret:
        secret = secrets.token_urlsafe(48)
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT secrets FROM sites WHERE id=?",(site_id,)).fetchone()
            stored = json.loads(row["secrets"])
            # Concurrent downloads must produce one stable site-specific key.
            if stored.get("secret"):
                secret = decrypt(stored["secret"])
            else:
                stored["secret"] = encrypt(secret)
                con.execute("UPDATE sites SET secrets=? WHERE id=?",(dump(stored),site_id))
    from .performance import ensure_tracking_key
    tracking_key = ensure_tracking_key(site_id)
    discovery_config = ai_discovery.ensure_config(site_id)
    indexnow_key = discovery_config['key']
    if not isinstance(indexnow_key,str) or not re.fullmatch(r'[a-f0-9]{32}',indexnow_key):
        raise ValueError('Siteye özel IndexNow doğrulama anahtarı geçersiz.')
    indexnow_url = discovery_config['keyLocation']
    stream = io.BytesIO()
    with zipfile.ZipFile(stream,"w",zipfile.ZIP_DEFLATED) as archive:
        connector_root = ROOT/"connectors"
        for file in connector_root.rglob("*"):
            if file.relative_to(connector_root).parts[0] not in ("php", "node"):
                continue
            if file.is_file() and (file.suffix.lower() in (".php",".mjs",".js",".md",".json",".example",".txt") or file.name=='.htaccess') and not any(part in ("node_modules",".git",".pytest_cache","__pycache__") for part in file.relative_to(connector_root).parts):
                archive.write(file,"connectors/"+file.relative_to(connector_root).as_posix())
        php=plan['platform']=='php'
        public_base=site['url'].rstrip('/')+('/seo-connector/icerik' if php else '/icerik')
        if php:
            for relative in ('connector.php','configuration.php','public.php','public-renderer.php','editorial.php','performance-tracking.php','icerik/index.php','icerik/.htaccess'):
                archive.write(connector_root/'php'/relative,'PUBLIC/seo-connector/'+relative)
            archive.writestr('PUBLIC/'+indexnow_key+'.txt',indexnow_key)
            def php_literal(value):return "'"+str(value).replace('\\','\\\\').replace("'","\\'")+"'"
            private="<?php\n// Place this file one level ABOVE public_html. Never upload it into PUBLIC.\nreturn [\n'secret'=>"+php_literal(secret)+",\n'storage'=>__DIR__.'/.ezar-seo-data',\n'siteUrl'=>"+php_literal(site['url'])+",\n'publicUrlBase'=>"+php_literal(public_base)+",\n'siteName'=>"+php_literal(site['name'])+",\n'trackingSiteId'=>"+php_literal(site_id)+",\n 'trackingKey'=>"+php_literal(tracking_key)+",\n 'trackingBaseUrl'=>"+php_literal(ORIGIN)+",\n];\n"
            archive.writestr('PRIVATE/.ezar-seo-config.php',private)
            archive.writestr('PRIVATE/catalog.example.json',dump({'complete':False,'items':[]}))
        from html import escape
        archive.writestr('MENU-BAGLANTISI.html','<a href="'+escape(public_base+'/',quote=True)+'">Bilgi Merkezi</a>\n')
        guide = ROOT/"docs"/"connector-guide.md"
        if guide.is_file():
            archive.write(guide,"connectors/README.md")
        else:
            archive.writestr("connectors/README.md","# Site bağlantısı\n\nPHP için php/connector.php ve php/render-example.php dosyalarını kullanın. Node için node/adapter.mjs dosyasını çalıştırın. site-configuration.env değerlerini sunucu ortamına tanımlayın; SEO_CONNECTOR_STORAGE web kökü dışında, kullanıcıya özel bir dizin olmalıdır. PHP dosyası ortam değişkenlerini okuyamıyorsa sunucu yöneticiniz PHP-FPM/Apache ortamını ayarlamalıdır. Connector URL'si HTTPS olmalıdır. Merkezden bağlantıyı test edin; yayın sayfalarının public URL'lerini renderer veya build sürecine bağlayın.\n")
        for guide_name in ("ikas-antigravity-handoff.txt","connection-quickstart.txt"):
            additional_guide = ROOT/"docs"/guide_name
            if additional_guide.is_file():
                archive.write(additional_guide,guide_name)
        archive.writestr("GELISTIRICI-TALIMATI.txt",plan["instructions"])
        indexnow_guide = f"\n\nINDEXNOW SAHİPLİK DOSYASI\nBu proje için doğrulama adresi: {indexnow_url}\nPHP: PUBLIC/{indexnow_key}.txt dosyasını public_html/{indexnow_key}.txt konumuna, sitenin köküne yükleyin; seo-connector klasörünün içine koymayın. İçeriği yalnız dosya adındaki anahtardır.\nNode: SEO_INDEXNOW_KEY ortam değerini paketteki gibi tanımlayın; yalnız /{indexnow_key}.txt tam kök yolunu aynı HTTPS alan adından mevcut Node sürecine yönlendirin. /v1 veya /icerik altına taşımayın; sitenin bütün kök trafiğini bu servise yönlendirmeyin.\nBu dosya connector veya ölçüm gizli anahtarını içermez. Dosyanın açılması veya IndexNow bildiriminin kabul edilmesi indekslenme, sıralama ya da AI önerisi garantisi değildir. Mevcut robots/training tercihleri bu kurulumla değiştirilmez.\n"
        archive.writestr("KURULUM-REHBERI.txt",setup.installation_guide(plan)+indexnow_guide)
        env = "\n".join(["# Bu dosya yalnızca bu site içindir. Web kökü dışında saklayın.","SEO_CONNECTOR_SECRET="+secret,"SEO_SITE_URL="+site["url"],"SEO_PUBLIC_URL_BASE="+public_base,"SEO_CONNECTOR_STORAGE=/REPLACE_WITH_PRIVATE_ABSOLUTE_STORAGE_PATH","", "# Node için bu değişkenleri sunucu işlemine tanımlayın. PHP için PRIVATE/.ezar-seo-config.php hazırdır.","# Anahtar merkezde bu site için zaten kayıtlıdır; tekrar oluşturmayın.","# Ayrıntılı kurulum: KURULUM-REHBERI.txt ve connectors/README.md.","# Bu paketi başka bir siteyle paylaşmayın; siteye özel kimlik anahtarı içerir.",""])
        env += "\n".join(["SEO_TRACKING_SITE_ID="+site_id,"SEO_TRACKING_KEY="+tracking_key,"SEO_TRACKING_BASE_URL="+ORIGIN,""])
        env += "\n".join(["# Bu projeye özel IndexNow sahiplik anahtarıdır; connector gizli anahtarı değildir.","SEO_INDEXNOW_KEY="+indexnow_key,""])
        archive.writestr("site-configuration.env",env)
        start = f"""Site: {site['name']}
Adres: {site['url']}
Kurulum platformu: {plan['platform']}

Önce KURULUM-REHBERI.txt dosyasını okuyun. GELISTIRICI-TALIMATI.txt geliştiriciye verilebilir; gizli anahtar içermez.

PHP / cPanel:
1. PUBLIC/seo-connector klasörünü public_html/seo-connector altına yükleyin. icerik/.htaccess gizli dosyasını da taşıyın; mevcut kök .htaccess dosyasını değiştirmeyin.
2. PRIVATE/.ezar-seo-config.php dosyasını public_html'in bir üstüne yerleştirin. Bu dosya siteye özel anahtarla hazırdır. PRIVATE klasörünü web köküne yüklemeyin.
3. PHP kullanıcısının özel depolama klasörünü oluşturup yazabilmesini sağlayın. Hazır ayarda bu klasör private config yanında .ezar-seo-data olur.
4. Hazır içerik merkezi {site['url'].rstrip('/')}/seo-connector/icerik/ adresindedir. MENU-BAGLANTISI.html içindeki bağlantıyı site menüsüne ekleyin. Apache rewrite yoksa rehberdeki PATH_INFO yolunu kullanın.
5. PUBLIC/{indexnow_key}.txt dosyasını public_html/{indexnow_key}.txt konumuna yükleyin. IndexNow doğrulama dosyası sitenin kökünde kalmalı; seo-connector altına koymayın.

Node / React:
1. connectors/node klasöründe npm ci --omit=dev çalıştırın.
2. site-configuration.env değerlerini çalışan sunucu işlemine tanımlayın. SEO_CONNECTOR_STORAGE değerini web kökü dışındaki gerçek özel klasörle değiştirin.
3. adapter.mjs servisini sürekli çalıştırın; /v1 ve /icerik yollarını aynı HTTPS alan adından bu servise yönlendirin. Hazır HTML yazıları, içerik listesi ve sitemap sunulur.
4. SEO_INDEXNOW_KEY değerini koruyun; yalnız /{indexnow_key}.txt tam kök yolunu bu Node sürecine yönlendirin. Diğer kök yollar sitenin mevcut uygulamasında kalır.
İçerik merkezi: {public_base}/
IndexNow doğrulama adresi: {indexnow_url}

Bir kez kurulan bu bölüm sonraki yayınları kendi alan adında otomatik gösterir. Mevcut CMS bloguna ayrıca kayıt isteniyorsa CMS alan eşlemesi yapılmalıdır. Ürünlerin tamamını içerden okumak için gerçek katalog/veritabanı export'u bağlanır; boş örnek katalog otomatik ürün keşfi sayılmaz. Her sitede müşteriye ait veritabanı yapısı geliştirici tarafından eşlenir.

Panelde bağlantı adresi: {plan['expectedConnectorUrl'] or 'Altyapıya uygun HTTPS adresini kaydedin.'}
Anahtar merkezde bu siteye kayıtlıdır; yeniden üretmeyin ve başka projede kullanmayın. WordPress yerleşik REST bağlantısı kullanır; ikas'a PHP/Node dosyaları yüklenmez.
Bağlantı testi imzalı site kimliği ve yayın kabiliyetini kontrol eder. İlk yayında gerçek URL, başlık ve görünür metin ayrıca doğrulanır. Sonra Otopilot ekranından çalışma saatlerini, otomatik yayını ve günlük sınırı yönetebilirsiniz.
"""
        archive.writestr("BASLANGIC.txt",start)
    stream.seek(0)
    activity(site_id,"Siteye özel bağlantı paketi oluşturuldu","Paket benzersiz bağlantı anahtarını içerir; güvenli saklayın.")
    return StreamingResponse(stream,media_type="application/zip",headers={"Content-Disposition":f'attachment; filename="site-{site_id}-connector.zip"',"Cache-Control":"no-store"})


@app.post("/api/sites/{site_id}/scan",status_code=202)
def scan_site(site_id:str):
    run_id = engine.new_run(site_id,"scan")
    return {"ok":True,"runId":run_id,"message":"Site taraması kuyruğa alındı."}


@app.post("/api/sites/{site_id}/run",status_code=202)
def run_site(site_id:str):
    run_id = engine.new_run(site_id)
    return {"ok":True,"runId":run_id,"message":"Siteye özel SEO çalışması kuyruğa alındı."}


@app.post("/api/sites/{site_id}/discover",status_code=202)
def discover_site(site_id:str):
    run_id = engine.new_run(site_id,"discovery")
    return {"ok":True,"runId":run_id,"message":"Siteyi araştırma ve tanıma işlemi kuyruğa alındı."}


@app.get("/api/sites/{site_id}/runs")
def get_site_runs(site_id:str):
    engine.get_site(site_id)
    with db() as con:
        return {"runs":[engine.run_record(r) for r in con.execute("SELECT * FROM runs WHERE site_id=? ORDER BY created_at DESC LIMIT 100",(site_id,))]}


@app.get("/api/sites/{site_id}/insights")
def site_insights(site_id:str):
    result = engine.insights(site_id)
    result["references"] = [{"title":"Google: Üretken AI içeriği ve kalite","url":"https://developers.google.com/search/docs/fundamentals/using-gen-ai-content"},{"title":"Google: AI görünürlüğü ve optimizasyon","url":"https://developers.google.com/search/docs/fundamentals/ai-optimization-guide"}]
    return result


@app.get("/api/sites/{site_id}/workspace")
def site_workspace(site_id:str):
    from .site_workspace import summary
    return summary(site_id)


@app.get("/api/runs")
def get_runs(siteId:str|None=None):
    with db() as con:
        rows = con.execute("SELECT * FROM runs "+("WHERE site_id=? " if siteId else "")+"ORDER BY created_at DESC LIMIT 200",(siteId,) if siteId else ()).fetchall()
    return {"runs":[engine.run_record(r) for r in rows]}


@app.get("/api/runs/{run_id}")
def get_run(run_id:str):
    with db() as con:
        row = con.execute("SELECT * FROM runs WHERE id=?",(run_id,)).fetchone()
    if not row:
        raise HTTPException(404,"Çalışma bulunamadı.")
    return engine.run_record(row)


@app.post("/api/runs/{run_id}/retry",status_code=202)
def retry_run(run_id:str):
    run = get_run(run_id)
    if run["status"] not in ("failed","waiting_config"):
        raise HTTPException(409,"Yalnızca başarısız veya ayar bekleyen çalışma yeniden denenebilir.")
    with db() as con:
        con.execute("UPDATE runs SET status='queued',error=NULL,finished_at=NULL WHERE id=?",(run_id,))
    engine.enqueue(run["siteId"],"run",run_id,reset=True)
    return {"ok":True,"runId":run_id}


@app.get("/api/contents")
def get_contents(siteId:str|None=None,status:str|None=None,type:str|None=None):
    filters,values = [],[]
    for key,value in (("site_id",siteId),("status",status),("type",type)):
        if value:
            filters.append(key+"=?")
            values.append(value)
    with db() as con:
        rows = con.execute("SELECT * FROM contents "+("WHERE "+" AND ".join(filters) if filters else "")+" ORDER BY created_at DESC LIMIT 500",values).fetchall()
    return {"contents":[engine.content_record(r) for r in rows]}


@app.post("/api/contents",status_code=201)
def add_content(payload:dict=Body(...)):
    site_id = payload.get("siteId")
    if not site_id:
        raise ValueError("İçeriğin sitesi seçilmelidir.")
    content_id = engine.create_content(site_id,payload)
    if payload.get("scheduledAt"):
        schedule_content(content_id,{"scheduledAt":payload["scheduledAt"]})
    return engine.fetch_content(content_id)


@app.get("/api/contents/{content_id}")
def get_content(content_id:str):
    return engine.fetch_content(content_id)


@app.patch("/api/contents/{content_id}")
def patch_content(content_id:str,payload:dict=Body(...)):
    old = engine.fetch_content(content_id)
    if old["status"] in ("publishing","published"):
        raise HTTPException(409,"Yayınlanan veya yayınlanmakta olan içerik buradan düzenlenemez.")
    if old.get("publicationTimestamp"):
        raise HTTPException(409,"Bu içerik hedefe aktarılmış olabilir. Önce canlı sayfa doğrulamasını tamamlayın; farklı metin için yeni taslak oluşturun.")
    if "siteId" in payload and payload["siteId"]!=old["siteId"]:
        raise ValueError("İçerik başka bir siteye taşınamaz.")
    clean,digest = engine.quality_gate(old["siteId"],{**old,**payload},current_id=content_id)
    with db() as con:
        require_mutable_content(con,content_id,old)
        con.execute("UPDATE contents SET data=?,type=?,body_hash=?,status='draft',approved_at=NULL,scheduled_at=NULL,last_error=NULL,updated_at=? WHERE id=?",(dump(clean),clean["type"],digest,now(),content_id))
        con.execute("DELETE FROM jobs WHERE kind='publish' AND ref_id=? AND status!='running'",(content_id,))
    return engine.fetch_content(content_id)


@app.post("/api/contents/{content_id}/approve")
def approve_content(content_id:str):
    item = engine.fetch_content(content_id)
    if item["status"] in ("publishing","published"):
        raise HTTPException(409,"İçerik zaten yayın aşamasında.")
    engine.quality_gate(item["siteId"],item,current_id=content_id,for_publish=True)
    with db() as con:
        require_mutable_content(con,content_id,item)
        con.execute("UPDATE contents SET status='approved',approved_at=?,updated_at=?,last_error=NULL WHERE id=?",(now(),now(),content_id))
    return engine.fetch_content(content_id)


@app.post("/api/contents/{content_id}/publish",status_code=202)
def publish_content(content_id:str):
    item = engine.fetch_content(content_id)
    if item["status"] == "published":
        return {"ok":True,"content":item,"message":"İçerik zaten yayınlandı."}
    if item["status"] == "publishing":
        return {"ok":True,"contentId":content_id,"message":"İçerik zaten yayın kuyruğunda."}
    if not item["approvedAt"]:
        raise HTTPException(409,"Önce içeriği inceleyip onaylayın.")
    engine.quality_gate(item["siteId"],item,current_id=content_id,for_publish=True)
    if engine.get_site(item["siteId"])["connectionType"]=="readonly":
        raise ValueError("Yayın için connector veya WordPress bağlantısı kurun.")
    with db() as con:
        require_mutable_content(con,content_id,item)
        con.execute("UPDATE contents SET status='publishing',scheduled_at=NULL,last_error=NULL,updated_at=? WHERE id=? AND status!='published'",(now(),content_id))
    engine.enqueue(item["siteId"],"publish",content_id,reset=True)
    return {"ok":True,"contentId":content_id,"message":"Yayın kuyruğuna alındı."}


@app.post("/api/contents/{content_id}/schedule")
def schedule_content(content_id:str,payload:dict=Body(...)):
    item = engine.fetch_content(content_id)
    if item["status"] in ("publishing","published"):
        raise HTTPException(409,"Bu içerik zaten yayın aşamasında.")
    raw = payload.get("scheduledAt","")
    try:
        scheduled = datetime.fromisoformat(raw.replace("Z","+00:00"))
        if scheduled.tzinfo is None:
            raise ValueError()
        if scheduled.timestamp() <= time.time():
            raise ValueError()
    except (ValueError,AttributeError,TypeError):
        raise ValueError("Gelecekteki bir zaman, saat dilimiyle birlikte girilmelidir.")
    engine.quality_gate(item["siteId"],item,current_id=content_id,for_publish=True)
    if engine.get_site(item["siteId"])["connectionType"]=="readonly":
        raise ValueError("Zamanlanmış yayın için connector veya WordPress bağlantısı kurun.")
    with db() as con:
        require_mutable_content(con,content_id,item)
        con.execute("UPDATE contents SET status='scheduled',scheduled_at=?,approved_at=?,updated_at=?,last_error=NULL WHERE id=?",(scheduled.astimezone(timezone.utc).isoformat(),now(),now(),content_id))
        con.execute("DELETE FROM jobs WHERE kind='publish' AND ref_id=? AND status!='running'",(content_id,))
    return engine.fetch_content(content_id)


@app.delete("/api/contents/{content_id}")
def delete_content(content_id:str):
    item = engine.fetch_content(content_id)
    if item["status"]=="publishing":
        raise HTTPException(409,"Yayınlanmakta olan içerik kaldırılamaz.")
    with db() as con:
        require_mutable_content(con,content_id,item,allow_published=True)
        con.execute("DELETE FROM jobs WHERE kind='publish' AND ref_id=?",(content_id,))
        con.execute("DELETE FROM contents WHERE id=?",(content_id,))
    return {"ok":True,"message":"Merkezdeki kayıt kaldırıldı; hedef sitedeki yayın değiştirilmedi."}


def require_mutable_content(con,content_id,previous,allow_published=False):
    """Lock and compare the actual row, not the API's earlier validation snapshot."""
    con.execute("BEGIN IMMEDIATE")
    row = con.execute("SELECT status,updated_at FROM contents WHERE id=?",(content_id,)).fetchone()
    if not row:
        raise HTTPException(404,"İçerik bulunamadı.")
    if row["status"]=="publishing" or (row["status"]=="published" and not allow_published) or con.execute("SELECT 1 FROM jobs WHERE kind='publish' AND ref_id=? AND status='running'",(content_id,)).fetchone():
        raise HTTPException(409,"İçerik şu anda yayınlanıyor veya yayınlandı; değişiklik uygulanmadı.")
    if row["updated_at"] != previous["updatedAt"]:
        raise HTTPException(409,"İçerik başka bir işlem tarafından güncellendi. Sayfayı yenileyin.")


SETTING_KEYS = {"tavilyKey","firecrawlKey","aiBaseUrl","aiKey","aiModel"}


@app.get("/api/settings")
def get_settings():
    config = engine.settings()
    flags = {key:bool(config.get(key)) for key in SETTING_KEYS}
    return {"tavilyKey":"","firecrawlKey":"","aiKey":"","aiBaseUrl":config.get("aiBaseUrl",""),"aiModel":config.get("aiModel",""),"configured":flags,"services":{"tavily":{"configured":flags["tavilyKey"]},"firecrawl":{"configured":flags["firecrawlKey"]},"ai":{"configured":all(flags[k] for k in ("aiKey","aiBaseUrl","aiModel"))}}}


@app.put("/api/settings")
def put_settings(payload:dict=Body(...)):
    for key,value in payload.items():
        if key not in SETTING_KEYS:
            continue
        if value is not None and (not isinstance(value,str) or len(value)>2000):
            raise ValueError("Ayarlar metin biçiminde olmalıdır.")
        if key=="aiBaseUrl" and value:
            validate_url(value,require_https=True)
    with db() as con:
        for key,value in payload.items():
            if key not in SETTING_KEYS:
                continue
            if value is None:
                con.execute("DELETE FROM settings WHERE key=?",(key,))
            elif value.strip():
                con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(key,encrypt(value.strip())))
    activity(None,"Entegrasyon ayarları güncellendi","API anahtarları şifrelenerek saklandı.")
    return get_settings()


@app.post("/api/settings/test")
def test_settings(payload:dict=Body(default={})):
    config = engine.settings()
    requested = payload.get("service")
    results = {}
    for service in ((requested,) if requested in ("tavily","firecrawl","ai") else ("tavily","firecrawl","ai")):
        try:
            if service=="tavily":
                if not config.get("tavilyKey"):
                    raise ValueError("Tavily API anahtarı girilmedi.")
                result = json_request("https://api.tavily.com/search",{"query":"site:developers.google.com/search SEO","max_results":1},{"Authorization":"Bearer "+config["tavilyKey"]})
                if "results" not in result:
                    raise ValueError("Arama servisi beklenen yanıtı vermedi.")
            elif service=="firecrawl":
                if not config.get("firecrawlKey"):
                    raise ValueError("Firecrawl API anahtarı girilmedi.")
                result = json_request("https://api.firecrawl.dev/v2/scrape",{"url":"https://example.com","formats":["markdown"]},{"Authorization":"Bearer "+config["firecrawlKey"]},timeout=90)
                if result.get("success") is not True:
                    raise ValueError("Firecrawl doğrulanamadı.")
            else:
                if not all(config.get(k) for k in ("aiBaseUrl","aiKey","aiModel")):
                    raise ValueError("AI URL, model veya API anahtarı eksik.")
                url = config["aiBaseUrl"].rstrip("/")
                if not url.endswith("/chat/completions"):
                    url += "/chat/completions"
                result = json_request(url,{"model":config["aiModel"],"messages":[{"role":"user","content":"Yalnızca OK yaz."}],"max_tokens":10},{"Authorization":"Bearer "+config["aiKey"]},timeout=60)
                if not result.get("choices"):
                    raise ValueError("AI servisi beklenen yanıtı döndürmedi.")
            results[service] = {"ok":True,"message":"Bağlantı doğrulandı."}
        except (ValueError,NetworkError) as exc:
            results[service] = {"ok":False,"message":str(exc)}
    return {"ok":all(r["ok"] for r in results.values()),"results":results,"services":results}


@app.get("/api/connections")
def connections():
    with db() as con:
        rows = con.execute("SELECT * FROM sites ORDER BY created_at DESC").fetchall()
    result = []
    for row in rows:
        site = site_record(row)
        sec = json.loads(row["secrets"])
        if site["connectionType"]=="ikas":
            configured = bool(sec.get("ikasMcpToken")) if site.get("ikasAuthMode","oauth")=="mcp" else bool(sec.get("ikasClientId") and sec.get("ikasClientSecret"))
        elif site["connectionType"]=="connector":
            configured = bool(sec.get("secret") and site.get("connectorUrl"))
        elif site["connectionType"]=="wordpress":
            configured = bool(sec.get("wpPassword") and site.get("wpUser"))
        else:
            configured = True
        result.append({"id":site["id"],"siteId":site["id"],"name":site["name"],"url":site["url"],"platform":site["platform"],"connectionType":site["connectionType"],"connectorUrl":site.get("connectorUrl"),"status":site["status"],"lastConnection":site.get("lastConnection"),"lastScan":site.get("lastScan"),"configured":configured,"message":site.get("connectionError")})
    return {"connections":result}


@app.get("/api/overview")
def overview():
    sites = get_sites()["sites"]
    with db() as con:
        total = con.execute("SELECT count(*) FROM contents").fetchone()[0]
        pending = con.execute("SELECT count(*) FROM contents WHERE status IN ('draft','approved','scheduled')").fetchone()[0]
        published = con.execute("SELECT count(*) FROM contents WHERE status='published'").fetchone()[0]
        rows = con.execute("SELECT * FROM runs ORDER BY created_at DESC LIMIT 10").fetchall()
        events = con.execute("SELECT * FROM activities ORDER BY id DESC LIMIT 20").fetchall()
        upcoming = con.execute("SELECT * FROM contents WHERE status='scheduled' ORDER BY scheduled_at LIMIT 10").fetchall()
    return {"stats":{"sites":len(sites),"connected":sum(s["status"]=="connected" for s in sites),"contents":total,"pending":pending,"published":published},"sites":sites,"runs":[engine.run_record(r) for r in rows],"activities":[{"id":r["id"],"siteId":r["site_id"],"title":r["title"],"detail":r["detail"],"kind":r["kind"],"createdAt":r["created_at"]} for r in events],"upcoming":[engine.content_record(r) for r in upcoming]}


@app.get("/downloads/{filename}")
def download(filename:str):
    allowed = {"ezar-seo-connectors.zip","ezar-seo-connector.php","ezar-seo-connector-node.mjs","ezar-seo-connector-node.js"}
    path = ROOT/"connectors"/filename
    if filename not in allowed or not path.is_file():
        raise HTTPException(404,"Dosya bulunamadı.")
    return FileResponse(path,filename=filename,media_type="application/zip" if filename.endswith(".zip") else "application/octet-stream")


@app.get("/{path:path}")
def frontend(path:str):
    if path=="api" or path.startswith("api/") or path=="downloads" or path.startswith("downloads/"):
        raise HTTPException(404,"Uç nokta bulunamadı.")
    target = (FRONTEND/path).resolve()
    if not target.is_relative_to(FRONTEND):
        raise HTTPException(404,"Dosya bulunamadı.")
    if target.is_file():
        return FileResponse(target)
    if FRONTEND.joinpath("index.html").is_file():
        return FileResponse(FRONTEND/"index.html",headers={"Cache-Control":"no-cache"})
    return JSONResponse({"message":"Arayüz derleniyor. API hazır."},status_code=503)
