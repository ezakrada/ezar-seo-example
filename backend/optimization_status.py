"""Compact, factual execution state for the site workspace; no model response bodies."""
from collections import Counter

from . import technical_seo,visibility,search_console,sem,service_areas
from .db import now


def summary(site_id):
    result={"generatedAt":now()}
    try:
        report=technical_seo.report(site_id)
        result["technical"]={"config":report["config"],"counts":dict(Counter(change["status"] for change in report["changes"])),"lastRun":report["lastRun"],"capabilities":report["capabilities"]}
    except Exception:
        result["technical"]={"state":"unavailable","counts":{},"lastRun":None}
    try:
        report=visibility.get_report(site_id)
        result["visibility"]={"config":{key:report["config"].get(key) for key in ("enabled","runHour","timezone")},"summary":report["summary"],"availability":report["availability"],"lastRun":{key:report["lastRun"].get(key) for key in ("id","status","finishedAt")} if report["lastRun"] else None}
    except Exception:
        result["visibility"]={"availability":{"state":"unavailable"},"summary":{},"lastRun":None}
    try:
        report=search_console.summary(site_id)
        data=report.get("data")
        result["searchConsole"]={"connection":report["connection"],"totals":data.get("totals") if data else None,"syncedAt":data.get("syncedAt") if data else None,"staleConfiguration":report.get("staleConfiguration",False)}
    except Exception:
        result["searchConsole"]={"connection":{"state":"unavailable","verified":False},"totals":None,"syncedAt":None}
    try:
        report=sem.overview(site_id)
        result["sem"]={"connection":report["connection"],"counts":dict(Counter(draft["state"] for draft in report["drafts"])),"draftCount":len(report["drafts"]),"capabilities":report["capabilities"]}
    except Exception:
        result["sem"]={"connection":{"state":"unavailable","verified":False},"counts":{},"draftCount":None}
    try:
        report=service_areas.summary(site_id)
        result["local"]={"verifiedAreas":len(report["areas"]),"areas":report["areas"][:12]}
    except Exception:
        result["local"]={"verifiedAreas":None,"areas":[]}
    return result


def enrich(streams,operations):
    for stream in streams:
        if stream["id"]=="seo":
            technical=operations["technical"]
            console=operations["searchConsole"]
            totals=console.get("totals")
            stream["execution"]={"technical":technical,"searchConsole":console}
            if totals is not None:
                stream["metrics"]={"searchClicks":totals.get("clicks"),"impressions":totals.get("impressions"),"averagePosition":totals.get("position"),"source":"google_search_console_api","syncedAt":console.get("syncedAt")}
            stream["limitations"]=["Teknik bulgular, uygulanmış değişikliklerden ayrı tutulur. Bir düzeltme yalnız kendi revizyonunun doğrulaması başarılıysa uygulanmış sayılır."]
            if not totals:
                stream["limitations"].append("Search Console verisi henüz alınmadığı için sıralama ve trafik ölçümü gösterilmiyor.")
        elif stream["id"]=="ai":
            measured=operations["visibility"]
            values=measured.get("summary",{})
            stream["execution"]=measured
            if values.get("observations",0)>0:
                stream["state"]="measured"
                stream["summary"]=str(values["observations"])+" markasız kategori sorusu yanıtı ölçüldü; gerçek model, yanıt ve kaynakları kaydedildi."
                stream["metrics"]={"apiObservations":values["observations"],"apiModelMentions":values.get("mentions"),"apiSameDomainLinks":values.get("citations"),"nativeWebVerifiedObservations":values.get("groundedObservations"),"recommendationShare":None,"observedAt":values.get("observedAt")}
            stream["limitations"]=["Görünürlük ölçümü seçilen sağlayıcının API yanıtıdır; tüketici uygulamalarının tamamını veya pazar payını temsil etmez.","Model yanıtındaki marka geçişi ve bağlantı, önerilme garantisi veya sıralama sonucu değildir."]
        elif stream["id"]=="sem":
            planning=operations["sem"]
            stream["execution"]=planning
            if planning.get("draftCount"):
                stream["state"]="drafts_ready"
                stream["summary"]=str(planning["draftCount"])+" siteye özel kampanya taslağı var. Google doğrulaması ve duraklatılmış oluşturma ayrı adımlardır."
            stream["limitations"]=["Kampanyalar yalnız duraklatılmış oluşturulabilir. Reklam harcaması ve aktif yayına alma bu akışta etkin değildir."]
            if not planning.get("connection",{}).get("verified"):
                stream["limitations"].append("Google Ads hesabının erişimi henüz doğrulanmadı.")
        elif stream["id"]=="geo":
            stream["execution"]=operations["local"]
            known={observation.get("title") for observation in stream["observations"]}
            for area in operations["local"].get("areas",[]):
                if area["location"] not in known:
                    stream["observations"].append({"id":"service-"+area["id"],"title":area["location"],"description":area["evidence"],"count":1,"urls":[area["url"]],"state":"observed"})
            stream["observedCount"]=sum(value.get("count",0) for value in stream["observations"])
            if stream["observedCount"] and stream["state"]=="waiting_evidence":
                stream["state"]="observed"
    return streams
