"""Session/CSRF protection is supplied by the existing app middleware."""
from fastapi import APIRouter, Body

from . import ai_discovery

router=APIRouter(prefix='/api/sites/{site_id}/ai-discovery',tags=['ai-discovery'])


@router.get('')
def report(site_id:str):
    return ai_discovery.report(site_id)


@router.patch('/config')
def configure(site_id:str,payload:dict=Body(...)):
    return {'siteId':site_id,'config':ai_discovery.configure(site_id,payload)}


@router.post('/check',status_code=202)
def check(site_id:str):
    return ai_discovery.queue_check(site_id,force=True)
