"""Authenticated routes for the site's own model API visibility evidence."""
from fastapi import APIRouter, Body, Depends, HTTPException, Request

from . import visibility


def authenticated(request: Request):
    if not getattr(request.state, "username", None):
        raise HTTPException(401, "Oturum açmanız gerekiyor.")


router = APIRouter(prefix="/api/sites/{site_id}/visibility", tags=["visibility"], dependencies=[Depends(authenticated)])


@router.get("")
def report(site_id: str):
    return visibility.get_report(site_id)


@router.patch("/config")
@router.patch("")
def configure(site_id: str, payload: dict = Body(...)):
    return {"config": visibility.update_config(site_id, payload)}


@router.post("/probes", status_code=201)
def create_probe(site_id: str, payload: dict = Body(...)):
    return {"probe": visibility.save_probe(site_id, payload)}


@router.patch("/probes/{probe_id}")
def update_probe(site_id: str, probe_id: str, payload: dict = Body(...)):
    return {"probe": visibility.save_probe(site_id, payload, probe_id)}


@router.delete("/probes/{probe_id}")
def remove_probe(site_id: str, probe_id: str):
    return visibility.delete_probe(site_id, probe_id)


@router.post("/run", status_code=202)
def start_run(site_id: str, payload: dict = Body(default={})):
    if set(payload) - {"operationId"}:
        raise ValueError("Yalnızca işlem kimliği gönderilebilir.")
    result = visibility.queue_run(site_id, operation_id=payload.get("operationId"))
    if result["status"] == "needs_config":
        raise HTTPException(409, result["message"])
    return result


@router.get("/runs/{operation_id}")
def history_run(site_id: str, operation_id: str):
    return visibility.get_run(site_id, operation_id)
