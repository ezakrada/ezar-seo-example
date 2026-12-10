"""Read-only, evidence-backed account of one site's actual SEO work."""
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import engine, providers
from .db import db, now


EVENTS = ("new", "changed", "retired", "reactivated")
FIELD_LABELS = {"title":"Başlık", "text":"İçerik", "image":"Görsel", "description":"Meta açıklama", "canonical":"Canonical", "h1":"Ana başlık", "robots":"İndeksleme", "hasStructuredData":"Yapılandırılmış veri", "productId":"Ürün kimliği", "active":"Yayın durumu"}


def _date(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _active(site, page):
    return page.get("active") is not False and page.get("status") not in ("retired", "deleted", "inactive", "unpublished") and engine.same_origin(site["url"],page.get("url", ""))


def _event(row):
    data = json.loads(row["data"])
    return {"id":row["id"],"url":row["url"],"title":str(data.get("title") or row["url"])[:500],"type":data.get("type","page"),"event":row["event"],"source":row["source"],"detectedAt":row["detected_at"],"active":data.get("active",True),"fields":data.get("fields",[]),"fieldLabels":[FIELD_LABELS.get(key,key) for key in data.get("fields",[])]}


def _event_summary(con, site_id, since, limit=20):
    condition = "site_id=?" + (" AND detected_at>?" if since else "")
    values = (site_id,since) if since else (site_id,)
    counts = dict.fromkeys(EVENTS,0)
    for row in con.execute("SELECT event,count(*) AS total FROM inventory_events WHERE "+condition+" GROUP BY event",values):
        if row["event"] in counts:
            counts[row["event"]] = row["total"]
    rows = con.execute("SELECT * FROM inventory_events WHERE "+condition+" ORDER BY detected_at DESC,id DESC LIMIT ?",(*values,limit+1)).fetchall()
    return {"since":since,"counts":counts,"eventCount":sum(counts.values()),"items":[_event(row) for row in rows[:limit]],"hasMore":len(rows)>limit}


def _recommendations(rows, sources):
    result = []
    for row in rows[:8] if isinstance(rows,list) else []:
        if not isinstance(row,dict):
            continue
        url = row.get("evidenceUrl")
        source = sources.get(url) if isinstance(url,str) else None
        quote, action = row.get("evidence"), row.get("action")
        if not source or not isinstance(quote,str) or len(quote.strip())<5 or not isinstance(action,str) or not action.strip():
            continue
        if engine.normalized(quote) not in engine.normalized(str(source.get("text") or "")):
            continue
        result.append({"action":action[:1200],"evidenceUrl":row["evidenceUrl"],"evidence":quote[:1500],"priority":row.get("priority") if row.get("priority") in ("high","medium","low") else "medium"})
    return result


def _workstreams(site, pages, published, latest):
    active = [page for page in pages if _active(site,page)]
    sources = {page["url"]:page for page in active}
    research = latest.get("research",{}) if isinstance(latest.get("research"),dict) else {}
    for source in research.get("sources",[]) if isinstance(research.get("sources"),list) else []:
        if not isinstance(source,dict) or not isinstance(source.get("url"),str) or not isinstance(source.get("text"),str):
            continue
        try:
            parsed = urlsplit(source["url"])
            if parsed.scheme not in ("https","http") or not parsed.hostname or parsed.username or parsed.password:
                continue
        except ValueError:
            continue
        # Current customer inventory supersedes an older research snapshot.
        # Removed customer products cannot be revived as recommendation proof.
        if engine.same_origin(site["url"],source["url"]):
            continue
        sources.setdefault(source["url"],source)
    plan = latest.get("plan",{}) if isinstance(latest.get("plan"),dict) else {}
    recommendations = {key:_recommendations(plan.get(key,[]),sources) for key in ("seo","geo","aiVisibility","sem")}
    crawled = [page for page in active if page.get("source")=="crawl" and isinstance(page.get("meta"),dict)]
    observations = []
    for code,label,key in (("description","Meta açıklama görülmedi","description"),("h1","Ana başlık görülmedi","h1"),("canonical","Canonical görülmedi","canonical"),("structuredData","Yapılandırılmış veri görülmedi","hasStructuredData")):
        urls = [page["url"] for page in crawled if key in page["meta"] and not page["meta"][key]]
        if urls:
            observations.append({"id":code,"title":label,"count":len(urls),"urls":urls[:8],"state":"observed"})
    blocked = [page["url"] for page in crawled if "noindex" in str(page["meta"].get("robots","")).casefold()]
    if blocked:
        observations.append({"id":"noindex","title":"Noindex tercihi gözlendi","count":len(blocked),"urls":blocked[:8],"state":"observed"})
    locations = []
    profile = site.get("profile",{}) if isinstance(site.get("profile"),dict) else {}
    for fact in profile.get("evidence",[]) if isinstance(profile.get("evidence"),list) else []:
        url = fact.get("url") if isinstance(fact,dict) else None
        source = sources.get(url) if isinstance(url,str) else None
        quote = str(fact.get("excerpt") or "") if isinstance(fact,dict) else ""
        if source and fact.get("field")=="locations" and quote and engine.normalized(quote) in engine.normalized(source.get("text", "")):
            locations.append({"id":"service-area-"+str(len(locations)),"title":str(fact.get("value") or "Doğrulanmış hizmet bölgesi")[:120],"count":1,"urls":[fact["url"]],"state":"observed"})
    ai_configured = providers.has_configured_ai()
    seo_state = "published" if published else "recommendations" if recommendations["seo"] else "observed" if active else "waiting_evidence"
    geo_published = [item for item in published if item["type"] in ("city","geo")]
    values = [
        {"id":"seo","title":"SEO","state":seo_state,"summary":"Yayınlanan içerikler, taramada gözlenen teknik durum ve kaynaklı öneriler.","published":published[:8],"observations":observations,"recommendations":recommendations["seo"],"nextAction":"Bulguları incele ve kaynaklı içerik planını çalıştır.","limitations":["Teknik bulgular gözlemdir; hedef sitenin kodunda uygulandığı anlamına gelmez.","Search Console bağlı olmadığı için sıralama ve trafik ölçülmüyor."],"metrics":{"searchClicks":None,"impressions":None,"averagePosition":None}},
        {"id":"geo","title":"GEO ve yerel görünürlük","state":"published" if geo_published else "recommendations" if recommendations["geo"] else "observed" if locations else "waiting_evidence","summary":"Kaynağı doğrulanmış hizmet bölgeleri ve konuma özel içerik çalışmaları.","published":geo_published[:8],"observations":locations[:8],"recommendations":recommendations["geo"],"nextAction":"Gerçek hizmet bölgesini doğrula; uygun konum varsa özgün içerik hazırla.","limitations":["Bir şehir sayfası veya harita sıralaması hizmet bölgesi kanıtı olmadan oluşturulmaz."],"metrics":{"localRank":None,"mapViews":None}},
        {"id":"ai","title":"AI görünürlüğü","state":"not_configured" if not ai_configured else "recommendations" if recommendations["aiVisibility"] else "observed" if active else "waiting_evidence","summary":"Sitenin ürün ve hizmet kaynaklarına dayanan AI görünürlük hazırlıkları.","published":[],"observations":[{"id":"source-catalog","title":"İncelenebilen site kaynağı","count":len(active),"urls":[page["url"] for page in active[:5]],"state":"observed"}] if active else [],"recommendations":recommendations["aiVisibility"],"nextAction":"Kaynaklı önerileri incele." if ai_configured else "AI sağlayıcısı ve görev modellerini yapılandır.","limitations":["Bir AI sisteminin işletmeyi önerdiği ölçülmedi; önerilme veya sıralama garantisi verilmez."],"metrics":{"aiMentions":None,"recommendationShare":None}},
        {"id":"sem","title":"SEM planı","state":"recommendations" if recommendations["sem"] else "not_configured","summary":"Kaynaklı reklam ve arama niyeti önerileri; reklam yayınlama bağlantısı bulunmuyor.","published":[],"observations":[],"recommendations":recommendations["sem"],"nextAction":"Önerileri reklam hesabında ayrıca değerlendir.","limitations":["Reklam hesabı bağlı değil. Kampanya açılmaz, bütçe harcanmaz."],"metrics":{"adSpend":None,"clicks":None,"conversions":None}},
    ]
    for item in values:
        item.update(publishedCount=len(published) if item["id"]=="seo" else len(geo_published) if item["id"]=="geo" else 0,observedCount=sum(observation["count"] for observation in item["observations"]),recommendationCount=len(item["recommendations"]))
    return values


def summary(site_id):
    site, stamp = engine.get_site(site_id), datetime.now(timezone.utc)
    pages = engine.inventory(site_id)
    with db() as con:
        tracking = con.execute("SELECT started_at FROM inventory_tracking WHERE site_id=?",(site_id,)).fetchone()
        latest_completed = con.execute("SELECT * FROM runs WHERE site_id=? AND kind='optimization' AND status='completed' ORDER BY finished_at DESC LIMIT 1",(site_id,)).fetchone()
        last_run = con.execute("SELECT * FROM runs WHERE site_id=? AND kind='optimization' ORDER BY created_at DESC LIMIT 1",(site_id,)).fetchone()
        content_rows = con.execute("SELECT * FROM contents WHERE site_id=? ORDER BY COALESCE(published_at,created_at) DESC",(site_id,)).fetchall()
        schedule = con.execute("SELECT last_date FROM schedules WHERE site_id=?",(site_id,)).fetchone()
        changes = _event_summary(con,site_id,(stamp-timedelta(days=7)).isoformat())
        changes["days"] = 7
        pending_since = latest_completed["finished_at"] if latest_completed else None
        pending = _event_summary(con,site_id,pending_since)
        pending_values = (site_id,pending_since) if pending_since else (site_id,)
        latest_events = "SELECT max(id) FROM inventory_events WHERE site_id=?"+(" AND detected_at>?" if pending_since else "")+" GROUP BY url"
        pending["count"] = con.execute("SELECT count(*) FROM ("+latest_events+")",pending_values).fetchone()[0]
        pending["counts"] = dict.fromkeys(EVENTS,0)
        for event in con.execute("SELECT event,count(*) AS total FROM inventory_events WHERE id IN ("+latest_events+") GROUP BY event",pending_values):
            if event["event"] in pending["counts"]:
                pending["counts"][event["event"]] = event["total"]
        pending_rows = con.execute("SELECT * FROM inventory_events WHERE id IN ("+latest_events+") ORDER BY detected_at DESC,id DESC LIMIT 21",pending_values).fetchall()
        pending.update(items=[_event(row) for row in pending_rows[:20]],hasMore=len(pending_rows)>20)
    contents = [{**engine.content_record(row),"type":row["type"]} for row in content_rows]
    published = [{"id":item["id"],"title":item["title"],"type":item["type"],"url":item["publishedUrl"],"publishedAt":item["publishedAt"]} for item in contents if item["status"]=="published" and item["publishedAt"] and item["publishedUrl"] and engine.same_origin(site["url"],item["publishedUrl"])]
    next_items = sorted((item for item in contents if item["status"]=="scheduled" and item["approvedAt"] and _date(item["scheduledAt"])),key=lambda item:_date(item["scheduledAt"]))
    next_publication = {key:next_items[0][key] for key in ("id","title","type","status","scheduledAt")} if next_items else None
    try:
        zone = ZoneInfo(site.get("timezone","Europe/Istanbul"))
    except ZoneInfoNotFoundError:
        zone = ZoneInfo("UTC")
    local = stamp.astimezone(zone)
    schedule_status=engine.automation_schedule_status(site,at_timestamp=stamp.timestamp())
    daily=engine.next_schedule_at(site,after_timestamp=stamp.timestamp()).astimezone(zone)
    last_monitor = _date(site.get("lastMonitorAt"))
    next_scan = last_monitor+timedelta(minutes=site.get("scanIntervalMinutes",60)) if last_monitor else stamp
    active = [page for page in pages if _active(site,page)]
    latest_result = json.loads(latest_completed["result"]) if latest_completed else {}
    counts = dict.fromkeys(("published","draft","approved","scheduled","publishing","failed"),0)
    counts.update(Counter(item["status"] for item in contents if item["status"] in counts))
    connection = {"type":site.get("connectionType","readonly"),"status":site.get("status","pending"),"lastVerifiedAt":site.get("lastConnection"),"apiVerified":site.get("ikasConnection",{}).get("verified",False) if site.get("connectionType")=="ikas" else bool(site.get("lastConnection") and site.get("status")=="connected"),"fileVerified":site.get("ikasPublication",{}).get("verified",False) if site.get("connectionType")=="ikas" else None,"hubState":site.get("ikasHub",{}).get("state") if site.get("connectionType")=="ikas" else None}
    published_today = sum(1 for item in published if _date(item["publishedAt"]) and _date(item["publishedAt"]).astimezone(zone).date()==local.date())
    from . import optimization_status
    operations=optimization_status.summary(site_id)
    workstreams=optimization_status.enrich(_workstreams(site,pages,published,latest_result),operations)
    return {"siteId":site_id,"generatedAt":now(),"operations":operations,"catalog":{"total":len(pages),"activeProducts":sum(page.get("type")=="product" for page in active),"retiredProducts":sum(page.get("type")=="product" and page.get("active") is False for page in pages),"activePages":sum(page.get("type")!="product" for page in active),"lastScan":site.get("lastScan"),"lastAttemptAt":site.get("lastCrawlAttemptAt"),"scanError":site.get("crawlError"),"sourceCounts":dict(Counter(page.get("source","unknown") for page in pages)),"sourceWarning":"Envanter, kaynaktan son görülen bilgidir. Kısmi veya başarısız tarama ürün kaldırıldığı anlamına gelmez.","historyStartedAt":tracking["started_at"] if tracking else None,"historyNotice":"Değişiklik geçmişi izleme başladıktan sonraki gerçek gözlemleri içerir; eski ürünler için geçmiş olay üretilmez.","changes":changes,"pending":pending},"automation":{"autopilot":bool(site.get("autopilot")),"monitorEnabled":bool(site.get("monitorEnabled")),"scanIntervalMinutes":site.get("scanIntervalMinutes",60),"publishMode":site.get("publishMode","review"),"dailyLimit":site.get("dailyLimit",1),"runHour":site.get("runHour",9),"runHours":engine.schedule_hours(site),"scheduleStatus":schedule_status,"timezone":site.get("timezone","Europe/Istanbul"),"nextScanAt":max(next_scan,stamp).isoformat() if site.get("monitorEnabled") else None,"nextDailyAt":daily.astimezone(timezone.utc).isoformat() if site.get("autopilot") else None,"dailyDue":bool(site.get("autopilot") and schedule_status["due"]),"lastDailyRun":{key:engine.run_record(last_run)[key] for key in ("id","status","error","createdAt","startedAt","finishedAt")} if last_run else None,"lastCompletedOptimizationAt":pending_since,"nextPublication":next_publication,"publishedToday":published_today,"remainingToday":max(0,site.get("dailyLimit",1)-published_today)},"publication":{"counts":counts,"lastPublishedAt":published[0]["publishedAt"] if published else None,"lastUrl":published[0]["url"] if published else None,"connection":connection},"workstreams":workstreams}
