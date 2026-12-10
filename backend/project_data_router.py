"""Authenticated project-scoped export and conservative retention controls."""
from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from . import project_data


def authenticated(request: Request):
    if not getattr(request.state, "username", None):
        raise HTTPException(401, "Oturum açmanız gerekiyor.")


router = APIRouter(prefix="/api/sites/{site_id}/data", tags=["project-data"], dependencies=[Depends(authenticated)])


@router.get("")
def report(site_id: str):
    return project_data.report(site_id)


@router.patch("/config")
def configure(site_id: str, payload: dict = Body(...)):
    return {"siteId": site_id, "config": project_data.configure(site_id, payload)}


@router.get("/runs/{run_id}")
def run_detail(site_id: str, run_id: str):
    try:
        return project_data.get_run(site_id, run_id)
    except project_data.ExportLimitError as exc:
        raise HTTPException(413, str(exc)) from None


@router.get("/export")
def export(site_id: str):
    try:
        bundle = project_data.build_export(site_id)
    except project_data.ExportLimitError as exc:
        raise HTTPException(413, str(exc)) from None
    except project_data.ExportBusy as exc:
        raise HTTPException(409, str(exc)) from None
    return StreamingResponse(bundle.chunks(), media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="' + bundle.filename + '"', "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}, background=BackgroundTask(bundle.cleanup))
