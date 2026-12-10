"""Authenticated SEM draft/validate/paused-create actions; no launch operation."""
from fastapi import APIRouter, Body, Request

from . import sem
from .workspace import identity

router = APIRouter(prefix="/api")


@router.get("/sites/{site_id}/sem")
def get_sem(site_id:str,request:Request):
    identity(request)
    return sem.overview(site_id)


@router.post("/sites/{site_id}/sem/campaigns",status_code=201)
def create(site_id:str,request:Request,payload:dict=Body(default={})):
    identity(request)
    return sem.create_draft(site_id,payload)


@router.patch("/sites/{site_id}/sem/campaigns/{campaign_id}")
def update(site_id:str,campaign_id:str,request:Request,payload:dict=Body(...)):
    identity(request)
    return sem.update_draft(site_id,campaign_id,payload)


@router.post("/sites/{site_id}/sem/campaigns/{campaign_id}/validate")
def validate(site_id:str,campaign_id:str,request:Request):
    identity(request)
    return sem.validate_campaign(site_id,campaign_id)


@router.post("/sites/{site_id}/sem/campaigns/{campaign_id}/create-paused")
def create_paused(site_id:str,campaign_id:str,request:Request,payload:dict=Body(...)):
    identity(request)
    if set(payload)!={"confirmPaused"} or payload.get("confirmPaused") is not True:
        raise ValueError("Yalnızca PAUSED kampanya oluşturmayı açıkça onaylayın.")
    return sem.create_paused(site_id,campaign_id)


@router.post("/sites/{site_id}/sem/campaigns/{campaign_id}/reconcile")
def reconcile(site_id:str,campaign_id:str,request:Request):
    identity(request)
    return sem.reconcile(site_id,campaign_id)
