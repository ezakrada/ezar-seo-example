"""Authenticated, project-specific source coverage and editorial topic memory."""
from fastapi import APIRouter, Body, Depends, Request

from . import engine, topic_strategy
from .workspace import identity


def authenticated(request:Request):
    return identity(request)


router = APIRouter(prefix="/api/sites/{site_id}/strategy",tags=["editorial-strategy"],dependencies=[Depends(authenticated)])


@router.get("")
def report(site_id:str):
    return topic_strategy.report(site_id)


@router.patch("")
def configure(site_id:str,payload:dict=Body(...)):
    return topic_strategy.configure(site_id,payload)


@router.post("/refresh")
def refresh(site_id:str):
    # Seeding is bounded and makes no provider call or publication reservation.
    # A real scheduled run later claims its own durable topic in a transaction.
    site = engine.get_site(site_id)
    topic_strategy.prepare(site_id,site,engine.inventory(site_id))
    return topic_strategy.report(site_id)
