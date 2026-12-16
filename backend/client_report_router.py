"""Beyaz etiketli aylık müşteri raporu API'si."""
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse

from . import client_report
from .workspace import identity


def authenticated(request: Request):
    return identity(request)


router = APIRouter(tags=["client-report"], dependencies=[Depends(authenticated)])


def _call(function, *args):
    try:
        return function(*args)
    except client_report.NotFound as exc:
        raise HTTPException(404, str(exc)) from None


@router.get("/api/reports/branding")
def get_branding():
    return client_report.branding()


@router.put("/api/reports/branding")
def save_branding(payload: dict = Body(...)):
    return client_report.save_branding(payload)


@router.get("/api/sites/{site_id}/reports/settings")
def get_settings(site_id: str):
    return _call(client_report.site_settings, site_id)


@router.put("/api/sites/{site_id}/reports/settings")
def save_settings(site_id: str, payload: dict = Body(...)):
    return _call(client_report.save_site_settings, site_id, payload)


@router.get("/api/sites/{site_id}/reports/monthly")
def monthly(site_id: str, month: str = ""):
    return _call(client_report.build, site_id, month or None)


@router.get("/api/sites/{site_id}/reports/monthly.html", response_class=HTMLResponse)
def monthly_html(site_id: str, month: str = ""):
    report = _call(client_report.build, site_id, month or None)
    # Rapor betik içermez; genel güvenlik başlıkları (CSP, noindex, no-store) ara katmanda eklenir.
    return HTMLResponse(client_report.render_html(report))
