"""Authenticated workspace preferences and bounded, site-scoped bulk actions."""
import json
import logging

from fastapi import APIRouter, Body, HTTPException, Request

from . import engine
from .db import db, dump, now

router = APIRouter(prefix="/api")
log = logging.getLogger("seo.workspace")
PREFERENCE_KEYS = {"favoriteModels","favoriteSiteIds","modelView","siteView"}


def init_schema():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS workspace_preferences(
            username TEXT PRIMARY KEY REFERENCES users(username) ON DELETE CASCADE,
            data TEXT NOT NULL,updated_at TEXT NOT NULL)""")


def identity(request):
    username = getattr(request.state,"username",None)
    if not isinstance(username,str) or not username:
        raise HTTPException(401,"Oturum açmanız gerekiyor.")
    return username


def text_id(value,label="Kimlik",limit=100):
    if not isinstance(value,str) or not value or value!=value.strip() or len(value)>limit or any(ord(c)<32 or ord(c)==127 for c in value):
        raise ValueError(label+" geçerli bir metin olmalıdır.")
    return value


def catalogs(con):
    sites = {row["id"] for row in con.execute("SELECT id FROM sites")}
    models = {}
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ai_providers'").fetchone():
        for row in con.execute("SELECT id,data FROM ai_providers"):
            data = json.loads(row["data"])
            known = {item["id"] for item in data.get("models",[]) if isinstance(item,dict) and isinstance(item.get("id"),str)}
            # A manually configured model remains a real selectable model when
            # the provider does not expose a model catalog.
            if isinstance(data.get("model"),str) and data["model"]:
                known.add(data["model"])
            models[row["id"]] = known
    return sites,models


def site_favorites(values,sites):
    if not isinstance(values,list) or len(values)>500:
        raise ValueError("En fazla 500 favori site seçilebilir.")
    clean = list(dict.fromkeys(text_id(value,"Site kimliği") for value in values))
    if any(value not in sites for value in clean):
        raise ValueError("Favori siteler arasında bulunamayan bir site var.")
    return clean


def model_favorites(values,models):
    if not isinstance(values,list) or len(values)>200:
        raise ValueError("En fazla 200 favori model seçilebilir.")
    clean,seen = [],set()
    for item in values:
        if not isinstance(item,dict) or set(item)!={"providerId","model"}:
            raise ValueError("Favori model providerId ve model içermelidir.")
        provider_id,model = text_id(item["providerId"],"Sağlayıcı kimliği"),text_id(item["model"],"Model",250)
        if provider_id not in models or model not in models[provider_id]:
            raise ValueError("Favori model seçili sağlayıcının kayıtlı modelleri arasında bulunamadı.")
        if (provider_id,model) not in seen:
            clean.append({"providerId":provider_id,"model":model})
            seen.add((provider_id,model))
    return clean


def read_preferences(con,username,sites,models):
    result = {"favoriteModels":[],"favoriteSiteIds":[],"modelView":"grid","siteView":"grid"}
    row = con.execute("SELECT data FROM workspace_preferences WHERE username=?",(username,)).fetchone()
    if not row:
        return result
    saved = json.loads(row["data"])
    for field in ("modelView","siteView"):
        if saved.get(field) in ("grid","list"):
            result[field] = saved[field]
    result["favoriteSiteIds"] = list(dict.fromkeys(value for value in saved.get("favoriteSiteIds",[]) if isinstance(value,str) and value in sites))
    for item in saved.get("favoriteModels",[]):
        if isinstance(item,dict) and isinstance(item.get("providerId"),str) and isinstance(item.get("model"),str) and item["model"] in models.get(item["providerId"],set()) and item not in result["favoriteModels"]:
            result["favoriteModels"].append({"providerId":item["providerId"],"model":item["model"]})
    return result


def update_preferences(username,payload=None,favorite_change=None):
    """Merge while holding one write lock, including atomic favorite toggles."""
    init_schema()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        sites,models = catalogs(con)
        current = read_preferences(con,username,sites,models)
        if payload is not None:
            if set(payload)-PREFERENCE_KEYS:
                raise ValueError("Bilinmeyen çalışma alanı tercihi.")
            for field,value in payload.items():
                if field in ("modelView","siteView"):
                    if value not in ("grid","list"):
                        raise ValueError("Görünüm grid veya list olmalıdır.")
                    current[field] = value
                elif field=="favoriteSiteIds":
                    current[field] = site_favorites(value,sites)
                else:
                    current[field] = model_favorites(value,models)
        if favorite_change is not None:
            if set(favorite_change)!={"kind","action","items"} or favorite_change.get("kind") not in ("models","sites") or favorite_change.get("action") not in ("add","remove"):
                raise ValueError("Favori işlemi kind, action ve items içermelidir.")
            items = favorite_change["items"]
            if not isinstance(items,list) or len(items)>200:
                raise ValueError("Bir işlemde en fazla 200 favori güncellenebilir.")
            field = "favoriteModels" if favorite_change["kind"]=="models" else "favoriteSiteIds"
            items = model_favorites(items,models) if field=="favoriteModels" else site_favorites(items,sites)
            if favorite_change["action"]=="add":
                for item in items:
                    if item not in current[field]:
                        current[field].append(item)
                if len(current[field])>(200 if field=="favoriteModels" else 500):
                    raise ValueError("Favori sayısı izin verilen sınırı aşıyor.")
            else:
                current[field] = [item for item in current[field] if item not in items]
        con.execute("INSERT INTO workspace_preferences(username,data,updated_at) VALUES(?,?,?) ON CONFLICT(username) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",(username,dump(current),now()))
    return current


@router.get("/preferences")
def get_preferences(request:Request):
    username = identity(request)
    init_schema()
    with db() as con:
        sites,models = catalogs(con)
        return read_preferences(con,username,sites,models)


@router.patch("/preferences")
def patch_preferences(request:Request,payload:dict=Body(...)):
    return update_preferences(identity(request),payload=payload)


@router.post("/preferences/favorites")
def mutate_favorites(request:Request,payload:dict=Body(...)):
    return update_preferences(identity(request),favorite_change=payload)


def automation_action(site_id,action):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT data FROM sites WHERE id=?",(site_id,)).fetchone()
        if not row:
            raise ValueError("Site bulunamadı.")
        data = json.loads(row["data"])
        if action=="pause":
            if not data.get("automationPaused"):
                data["automationBeforePause"] = {"autopilot":data.get("autopilot") is True,"monitorEnabled":data.get("monitorEnabled") is True}
            data.update(autopilot=False,monitorEnabled=False,automationPaused=True,automationPausedAt=now())
            status,message = "paused","Periyodik çalışma duraklatıldı."
        else:
            saved = data.get("automationBeforePause")
            if data.get("automationPaused") and isinstance(saved,dict):
                data.update(autopilot=saved.get("autopilot") is True,monitorEnabled=saved.get("monitorEnabled") is True)
                message = "Duraklatmadan önceki otomasyon ayarları geri yüklendi."
            else:
                message = "Mevcut otomasyon ayarları korundu; geri yüklenecek duraklatma kaydı yok."
            data["automationPaused"] = False
            data.pop("automationBeforePause",None)
            data.pop("automationPausedAt",None)
            status = "resumed"
        con.execute("UPDATE sites SET data=? WHERE id=?",(dump(data),site_id))
        con.execute("INSERT INTO activities(site_id,title,detail,kind,created_at) VALUES(?,?,?,?,?)",(site_id,"Otomasyon duraklatıldı" if action=="pause" else "Otomasyon ayarları geri yüklendi",message,"info",now()))
    return {"siteId":site_id,"ok":True,"status":status,"message":message}


@router.post("/sites/bulk")
def bulk_sites(request:Request,payload:dict=Body(...)):
    identity(request)
    if set(payload)!={"siteIds","action"} or payload.get("action") not in ("discover","scan","optimize","pause","resume"):
        raise ValueError("Geçerli bir toplu site işlemi seçin.")
    values = payload["siteIds"]
    if not isinstance(values,list) or not 1<=len(values)<=50:
        raise ValueError("Bir işlemde 1–50 site seçin.")
    site_ids = list(dict.fromkeys(text_id(value,"Site kimliği") for value in values))
    action = payload["action"]
    results = []
    for site_id in site_ids:
        try:
            if action in ("pause","resume"):
                result = automation_action(site_id,action)
            else:
                run_id = engine.new_run(site_id,{"discover":"discovery","scan":"scan","optimize":"optimization"}[action])
                result = {"siteId":site_id,"ok":True,"status":"queued","runId":run_id,"message":"Site işlemi kuyruğa alındı; mevcut yayın kuralları uygulanır."}
            results.append(result)
        except (ValueError,HTTPException) as exc:
            message = str(exc.detail) if isinstance(exc,HTTPException) else str(exc)
            results.append({"siteId":site_id,"ok":False,"status":"error","error":message[:500]})
        except Exception:
            log.exception("bulk_site_action_failed site_id=%s action=%s",site_id,action)
            results.append({"siteId":site_id,"ok":False,"status":"error","error":"Site işlemi tamamlanamadı. Diğer sitelerin sonuçlarını kontrol edin."})
    counts = {"total":len(results),"succeeded":sum(item["ok"] for item in results),"failed":sum(not item["ok"] for item in results)}
    counts.update({status:sum(item["status"]==status for item in results) for status in ("queued","paused","resumed")})
    return {"results":results,"counts":counts}
