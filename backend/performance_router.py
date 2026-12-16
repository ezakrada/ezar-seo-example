"""Authenticated reports and a separately bounded public signal collector."""
import json

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from . import performance
from .client_ip import client_address
from .workspace import identity

def authenticated(request:Request):
    return identity(request)


router=APIRouter(prefix="/api/sites/{site_id}/performance",tags=["performance"],dependencies=[Depends(authenticated)])
public_router=APIRouter(prefix="/public/performance",tags=["reading-signals"])


@router.get("")
def report(site_id:str,days:int=28):
    return performance.report(site_id,days)


@router.get("/article")
def article(site_id:str,url:str,days:int=28):
    return performance.article_report(site_id,url,days)


@router.patch("/config")
def configure(site_id:str,payload:dict=Body(...)):
    return {"config":performance.configure(site_id,payload)}


@router.get("/tracking")
def tracking(site_id:str):
    return performance.tracking_info(site_id)


@router.post("/queries",status_code=201)
def queries(site_id:str,payload:dict=Body(...)):
    return {"trackedQueries":performance.save_queries(site_id,payload)}


@router.delete("/queries/{query_id}")
def delete_query(site_id:str,query_id:str):
    return performance.delete_query(site_id,query_id)


@router.post("/rankings/sync",status_code=202)
def sync_rankings(site_id:str):
    return performance.queue_rank_sync(site_id)


@public_router.get("/tracker.js")
def tracker():
    return Response(performance.TRACKER_JS,media_type="text/javascript",headers={"Cache-Control":"public, max-age=3600","X-Content-Type-Options":"nosniff"})


@public_router.options("/{site_id}/events")
def preflight(site_id:str,request:Request):
    with performance.db() as con:site=performance._site(con,site_id)
    origin=request.headers.get("origin")
    if origin!=performance._origin(site["url"]):raise HTTPException(403,"Ölçüm kaynağı doğrulanamadı.")
    return Response(status_code=204,headers={"Access-Control-Allow-Origin":origin,"Access-Control-Allow-Methods":"POST, OPTIONS","Access-Control-Allow-Headers":"Content-Type","Access-Control-Max-Age":"600","Vary":"Origin"})


@public_router.post("/{site_id}/events",status_code=202)
async def event(site_id:str,request:Request):
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>4096:raise HTTPException(413,"Ölçüm bildirimi çok büyük.")
    try:payload=json.loads(raw)
    except (ValueError,UnicodeError):raise HTTPException(400,"Ölçüm bildirimi JSON olmalıdır.") from None
    try:
        result=performance.collect(site_id,payload,origin=request.headers.get("origin"),user_agent=request.headers.get("user-agent",""),referer=request.headers.get("referer"),client=client_address(request))
    except ValueError as exc:raise HTTPException(400,str(exc)) from None
    origin=request.headers.get("origin","")
    return JSONResponse(result,status_code=202,headers={"Access-Control-Allow-Origin":origin,"Vary":"Origin","Cache-Control":"no-store"})
