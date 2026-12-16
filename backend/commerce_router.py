"""E-ticaret katalog bağlantıları ve katalog SEO denetimi API'si."""
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from .commerce import store
from .network import NetworkError
from .workspace import identity


def authenticated(request: Request):
    return identity(request)


router = APIRouter(prefix="/api/sites/{site_id}/commerce", tags=["commerce"], dependencies=[Depends(authenticated)])
public_router = APIRouter(prefix="/public/commerce", tags=["commerce-oauth"])


def _call(function, *args):
    try:
        return function(*args)
    except store.NotFound as exc:
        raise HTTPException(404, str(exc)) from None
    except NetworkError as exc:
        raise HTTPException(502, str(exc)) from None


@router.get("")
def overview(site_id: str):
    return {"siteId": site_id, "connection": _call(store.connection, site_id), "snapshot": _call(store.snapshot_summary, site_id),
            "exampleMode": store.example_mode()}


@router.put("/connection")
def save_connection(site_id: str, payload: dict = Body(...)):
    return _call(store.save_connection, site_id, payload)


@router.delete("/connection")
def delete_connection(site_id: str):
    _call(store.delete_connection, site_id)
    return {"ok": True, "message": "Bağlantı ve kayıtlı kimlik bilgileri kaldırıldı; mağazadaki veriler değiştirilmedi."}


@router.post("/ideasoft/authorize")
def ideasoft_authorize(site_id: str):
    return _call(store.start_ideasoft_authorization, site_id)


@router.post("/sync")
def sync(site_id: str):
    return _call(store.sync, site_id)


@router.get("/audit")
def audit(site_id: str):
    return _call(store.audit, site_id)


@router.get("/products")
def products(site_id: str, q: str = "", limit: int = 50):
    return {"products": _call(store.products, site_id, q[:100], limit)}


@router.get("/marketplace/rules")
def marketplace_rules(site_id: str):
    return _call(store.marketplace_rules, site_id)


@router.put("/marketplace/rules")
def save_marketplace_rules(site_id: str, payload: dict = Body(...)):
    return _call(store.save_marketplace_rules, site_id, payload)


@router.post("/marketplace/preview")
def marketplace_preview(site_id: str, payload: dict = Body(...)):
    return _call(store.marketplace_preview, site_id, payload)


@router.post("/marketplace/validate")
def marketplace_validate(site_id: str, payload: dict = Body(...)):
    return _call(store.marketplace_validate, site_id, payload)


_PAGE = ("<!doctype html><html lang=\"tr\"><meta charset=\"utf-8\"><title>IdeaSoft bağlantısı</title>"
         "<body style=\"font-family:system-ui;padding:3rem;max-width:36rem\"><h1>{title}</h1><p>{body}</p>"
         "<p><a href=\"/#sites\">Panele dön</a></p></body></html>")


@public_router.get("/ideasoft/callback")
def ideasoft_callback(state: str = "", code: str = "", error: str = ""):
    if error:
        return HTMLResponse(_PAGE.format(title="Yetkilendirme tamamlanmadı", body="IdeaSoft yetkilendirmeyi reddetti. Panelden yeniden deneyebilirsiniz."), status_code=400)
    try:
        store.complete_ideasoft_authorization(state, code)
    except (ValueError, NetworkError) as exc:
        from html import escape
        return HTMLResponse(_PAGE.format(title="Yetkilendirme tamamlanmadı", body=escape(str(exc))), status_code=400)
    return RedirectResponse("/#sites", status_code=303)
