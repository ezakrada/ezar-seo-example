"""Authenticated routes; app middleware owns sessions and browser-origin checks."""
from fastapi import APIRouter, Body

from . import technical_seo


router = APIRouter(prefix="/api/sites/{site_id}/technical",tags=["technical-seo"])


@router.get("")
def report(site_id:str):
    return technical_seo.report(site_id)


@router.patch("/config")
def configure(site_id:str,payload:dict=Body(...)):
    return {"siteId":site_id,"config":technical_seo.configure(site_id,payload)}


@router.post("/scan",status_code=202)
def scan(site_id:str):
    return technical_seo.queue_task(site_id,"scan")


@router.post("/apply",status_code=202)
def apply(site_id:str,payload:dict=Body(...)):
    return technical_seo.queue_task(site_id,"apply",payload)


@router.post("/revisions/{revision_id}/rollback",status_code=202)
def rollback(site_id:str,revision_id:str):
    return technical_seo.queue_task(site_id,"rollback",{"revisionId":revision_id})
