"""Independent, site-bound optimization work; editorial publication keeps its own worker."""
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from . import technical_seo, visibility, google_integration, search_console, sem, autonomy, project_data, performance, performance_installer, topic_strategy, ai_discovery
from .db import db, site_record

log=logging.getLogger("seo.optimization")
KINDS=("technical","visibility","search_console","sem_plan","autonomy","project_maintenance","ai_discovery")
_last_cleanup=0


def init_schema():
    technical_seo.init_schema()
    visibility.init_schema()
    google_integration.init_schema()
    search_console.init_schema()
    sem.init_schema()
    autonomy.init_schema()
    project_data.init_schema()
    performance.init_schema()
    performance_installer.init_schema()
    topic_strategy.init_schema()
    ai_discovery.init_schema()


def schedule_tick():
    global _last_cleanup
    init_schema()
    import time
    if time.time()-_last_cleanup>300:
        try:
            project_data.global_maintenance()
            performance.maintenance()
            _last_cleanup=time.time()
        except Exception as exc:
            log.warning('export_cleanup_unavailable error_type=%s',type(exc).__name__)
    with db() as con:
        sites=[site_record(row) for row in con.execute("SELECT * FROM sites")]
    for site in sites:
        # A failed integration never suppresses another integration or the core
        # editor/publisher. No credentials, raw response or prompt enters logs.
        tasks=[("autonomy",autonomy.queue_due),("technical",technical_seo.queue_due),("visibility",visibility.queue_due),("project_maintenance",project_data.queue_due),("ai_discovery",ai_discovery.queue_due)]
        local=datetime.now(ZoneInfo(site.get("timezone","Europe/Istanbul")))
        if site.get("autopilot") and local.hour>=site.get("runHour",9):
            tasks.extend([("search_console",search_console.queue_due),("sem_plan",sem.queue_due),("performance",performance.queue_due)])
        for kind,enqueue in tasks:
            try:
                enqueue(site["id"])
            except Exception as exc:
                log.warning("schedule_unavailable site_id=%s kind=%s error_type=%s",site["id"],kind,type(exc).__name__)


def execute(job):
    site_id,reference=job["site_id"],job["ref_id"]
    if job["kind"]=="ai_discovery":
        return ai_discovery.execute_job(site_id,reference)
    if job["kind"]=="autonomy":
        return autonomy.execute_job(site_id,reference)
    if job["kind"]=="project_maintenance":
        return project_data.execute_job(site_id,reference)
    if job["kind"]=="technical":
        return technical_seo.execute_job(site_id,reference)
    if job["kind"]=="visibility":
        return visibility.run_for_site(site_id,operation_id=reference)
    if job["kind"]=="search_console":
        return search_console.run_for_site(site_id,reference)
    if job["kind"]=="sem_plan":
        return sem.prepare_for_site(site_id,reference)
    raise ValueError("Optimizasyon görev türü desteklenmiyor.")
