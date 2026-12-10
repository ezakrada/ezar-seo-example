from fastapi import APIRouter
from . import autonomy

router=APIRouter(prefix='/api/sites/{site_id}/automation',tags=['project-automation'])

@router.get('')
def report(site_id:str):
    return autonomy.report(site_id)

@router.post('/check',status_code=202)
def check(site_id:str):
    return autonomy.queue_due(site_id,force=True)
