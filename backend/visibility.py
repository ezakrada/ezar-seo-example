"""Tenant-scoped observations of configured model APIs, never app market share."""
import hashlib
import json
import re
import time
import unicodedata
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from . import providers
from .db import db, dump, now
from .network import NetworkError, json_request, validate_url
from .security import decrypt, encrypt

PRIMARY_LIMIT = 4
FALLBACK_LIMIT = 2
MAX_QUERIES = 2
MAX_ROUTES = 2
RUN_SECONDS = 240
RAW_RESPONSE_BYTES = 160_000
KINDS = {"category_recommendation", "brand_awareness"}


class VisibilityPending(NetworkError):
    """An active durable lease can be retried without sending another API call."""


LIMITATIONS = [
    "Sonuçlar yalnızca seçilen sağlayıcı API'sinin belirtilen tarih ve sorguya verdiği yanıttır; ChatGPT/Gemini gibi tüketici uygulamalarındaki görünürlük veya pazar payı değildir.",
    "Markanın anılması, önerildiğini veya olumlu değerlendirildiğini kanıtlamaz. Markasız kategori sorguları ve doğrudan marka bilinirliği sorguları ayrı raporlanır.",
    "Standart model yanıtındaki bağlantılar doğrulanmış web kaynağı sayılmaz. Yerleşik web araması ve bağımsız kaynak okuması ayrı kanıt gerektirir.",
    "Hata, erişilemeyen model, eksik yanıt ve ölçülmeyen kayıtlar sıfır görünürlük olarak sayılmaz. Tekrarlanan gerçek model aynı sorguda iki kez sayılmaz.",
    "API sağlayıcısının bildirdiği model adı kaydedilir; modelin gerçek üreticisi bağımsız olarak doğrulanmış kabul edilmez. Sıralama veya AI önerisi garantisi verilmez.",
]


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS visibility_configs(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS visibility_probes(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,kind TEXT NOT NULL,enabled INTEGER NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_visibility_probes_site ON visibility_probes(site_id,created_at);
        CREATE TABLE IF NOT EXISTS visibility_runs(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,operation_key TEXT NOT NULL,status TEXT NOT NULL,data TEXT NOT NULL,created_at TEXT NOT NULL,started_at TEXT,finished_at TEXT,lease_until REAL NOT NULL DEFAULT 0,UNIQUE(site_id,operation_key));
        CREATE INDEX IF NOT EXISTS idx_visibility_runs_site ON visibility_runs(site_id,created_at DESC);
        CREATE TABLE IF NOT EXISTS visibility_attempts(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,run_id TEXT NOT NULL REFERENCES visibility_runs(id) ON DELETE CASCADE,probe_id TEXT NOT NULL,route_id TEXT NOT NULL,attempt_index INTEGER NOT NULL,budget_kind TEXT,reserved INTEGER NOT NULL DEFAULT 0,status TEXT NOT NULL,data TEXT NOT NULL,response TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL,finished_at TEXT,UNIQUE(run_id,probe_id,route_id,attempt_index));
        CREATE INDEX IF NOT EXISTS idx_visibility_attempts_budget ON visibility_attempts(site_id,created_at,budget_kind,reserved);
        """)
        if "lease_until" not in {row["name"] for row in con.execute("PRAGMA table_info(visibility_runs)")}:
            con.execute("ALTER TABLE visibility_runs ADD COLUMN lease_until REAL NOT NULL DEFAULT 0")


def _site(site_id):
    with db() as con:
        row = con.execute("SELECT id,data FROM sites WHERE id=?", (site_id,)).fetchone()
    if not row:
        raise ValueError("Web sitesi bulunamadı.")
    return {**json.loads(row["data"]), "id": row["id"]}


def _text(value, label, minimum=1, maximum=500):
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= maximum or any(unicodedata.category(c).startswith("C") for c in value):
        raise ValueError(label + " geçerli bir metin olmalıdır.")
    return value.strip()


def _normalize(value):
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).replace("ı", "i").split())


def _host(value):
    try:
        return (urlsplit(value).hostname or "").casefold().removeprefix("www.")
    except (ValueError, TypeError):
        return ""


def _brand_aliases(site):
    host = _host(site["url"])
    values = [site.get("name"), site.get("profile", {}).get("name"), host, host.split(".")[0]]
    generic = {"teknik", "makine", "makina", "reklam", "sanayi", "ticaret", "online", "store", "shop", "hizmet", "ltd", "limited", "sirketi", "anonim"}
    result = set()
    for value in values:
        text = _normalize(value)
        if len(text) >= 3 and text not in generic:
            result.add(text)
        for token in re.findall(r"[a-z0-9]+", text):
            if len(token) >= 4 and token not in generic and token not in {"https", "http", "example"}:
                result.add(token)
                break
    return sorted(result, key=len, reverse=True)


def _mentions(value, aliases):
    text = _normalize(value)
    return [alias for alias in aliases if re.search(r"(?<![a-z0-9])" + re.escape(alias) + r"(?![a-z0-9])", text)]


def _day(site):
    zone = ZoneInfo(site.get("timezone") or "Europe/Istanbul")
    current = datetime.now(zone)
    start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    return current.date().isoformat(), start.astimezone(timezone.utc).isoformat(), (start + timedelta(days=1)).astimezone(timezone.utc).isoformat()


def get_config(site_id):
    init_schema()
    site = _site(site_id)
    default = {"enabled": False, "runHour": (int(site.get("runHour", 9)) + 1) % 24, "queryIds": [], "modelRoutes": []}
    with db() as con:
        con.execute("INSERT INTO visibility_configs(site_id,data,updated_at) VALUES(?,?,?) ON CONFLICT(site_id) DO NOTHING", (site_id, dump(default), now()))
        row = con.execute("SELECT * FROM visibility_configs WHERE site_id=?", (site_id,)).fetchone()
    return {**json.loads(row["data"]), "version": row["version"], "updatedAt": row["updated_at"], "timezone": site.get("timezone", "Europe/Istanbul"), "limits": {"queries": MAX_QUERIES, "modelRoutes": MAX_ROUTES, "primaryCallsPerDay": PRIMARY_LIMIT, "fallbackCallsPerDay": FALLBACK_LIMIT}}


def _cancel_queued(con, site_id):
    message = "Görünürlük ayarları değişti; eski sorgu anlık görüntüsü çalıştırılmadı."
    con.execute("UPDATE jobs SET status='failed',last_error=? WHERE site_id=? AND kind='visibility' AND status='queued'", (message, site_id))
    con.execute("UPDATE visibility_runs SET status='cancelled',finished_at=? WHERE site_id=? AND status='queued'", (now(), site_id))


def update_config(site_id, payload):
    old = get_config(site_id)
    if not isinstance(payload, dict) or set(payload) - {"enabled", "runHour", "queryIds", "modelRoutes"}:
        raise ValueError("Görünürlük ayarları enabled, runHour, queryIds ve modelRoutes alanlarını kabul eder.")
    clean = {key: old[key] for key in ("enabled", "runHour", "queryIds", "modelRoutes")}
    if "enabled" in payload:
        if not isinstance(payload["enabled"], bool):
            raise ValueError("Günlük görünürlük ölçümü açık/kapalı olmalıdır.")
        clean["enabled"] = payload["enabled"]
    if "runHour" in payload:
        hour = payload["runHour"]
        if not isinstance(hour, int) or isinstance(hour, bool) or not 0 <= hour <= 23:
            raise ValueError("Çalışma saati 0–23 arasında olmalıdır.")
        clean["runHour"] = hour
    if "queryIds" in payload:
        ids = payload["queryIds"]
        if not isinstance(ids, list) or len(ids) > MAX_QUERIES or any(not isinstance(value, str) for value in ids) or len(set(ids)) != len(ids):
            raise ValueError("En fazla iki farklı sorgu seçilebilir.")
        with db() as con:
            own = {row["id"] for row in con.execute("SELECT id FROM visibility_probes WHERE site_id=?", (site_id,))}
        if set(ids) - own:
            raise ValueError("Sorgu bu web sitesine ait değil.")
        clean["queryIds"] = ids
    if "modelRoutes" in payload:
        routes = payload["modelRoutes"]
        if not isinstance(routes, list) or len(routes) > MAX_ROUTES:
            raise ValueError("En fazla iki bağımsız model ölçüm sırası seçilebilir.")
        clean["modelRoutes"], used = [], set()
        for route in routes:
            if not isinstance(route, dict) or set(route) - {"id", "models", "webSearch"}:
                raise ValueError("Model ölçüm sırası id, models ve webSearch içermelidir.")
            models = route.get("models")
            if not isinstance(models, list) or not 1 <= len(models) <= 2:
                raise ValueError("Bir ölçüm sırası ana model ve en fazla bir yedek model içerebilir.")
            models = providers.validate_routes({"research": models})["research"]
            identifier = _text(route.get("id") or uuid.uuid4().hex, "Model sırası kimliği", maximum=100)
            if identifier in used or not re.fullmatch(r"[a-zA-Z0-9_-]+", identifier):
                raise ValueError("Model sırası kimlikleri farklı ve geçerli olmalıdır.")
            if not isinstance(route.get("webSearch", False), bool):
                raise ValueError("Yerleşik web araştırması açık/kapalı olmalıdır.")
            used.add(identifier)
            clean["modelRoutes"].append({"id": identifier, "models": models, "webSearch": route.get("webSearch", False)})
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        actual = con.execute("SELECT version FROM visibility_configs WHERE site_id=?", (site_id,)).fetchone()
        if actual["version"] != old["version"]:
            raise ValueError("Görünürlük ayarları değişti. Sayfayı yenileyip tekrar kaydedin.")
        con.execute("UPDATE visibility_configs SET data=?,version=version+1,updated_at=? WHERE site_id=?", (dump(clean), now(), site_id))
        _cancel_queued(con, site_id)
    return get_config(site_id)


def list_probes(site_id):
    init_schema()
    _site(site_id)
    with db() as con:
        rows = con.execute("SELECT * FROM visibility_probes WHERE site_id=? ORDER BY created_at,id", (site_id,)).fetchall()
    return [{**json.loads(row["data"]), "id": row["id"], "kind": row["kind"], "enabled": bool(row["enabled"]), "createdAt": row["created_at"], "updatedAt": row["updated_at"]} for row in rows]


def save_probe(site_id, payload, probe_id=None):
    get_config(site_id)
    site = _site(site_id)
    old = next((probe for probe in list_probes(site_id) if probe["id"] == probe_id), None)
    if probe_id and not old:
        raise ValueError("Görünürlük sorgusu bu web sitesinde bulunamadı.")
    if not isinstance(payload, dict) or set(payload) - {"query", "kind", "enabled", "label"}:
        raise ValueError("Sorgu query, kind, enabled ve label alanlarını kabul eder.")
    value = {**(old or {}), **payload}
    query = _text(value.get("query"), "Ölçüm sorusu", 10, 500)
    kind = value.get("kind", "category_recommendation")
    if kind not in KINDS or not isinstance(value.get("enabled", True), bool):
        raise ValueError("Sorgu türü veya etkinlik bilgisi geçersiz.")
    mentioned = _mentions(query, _brand_aliases(site))
    if kind == "category_recommendation" and (mentioned or re.search(r"https?://|www\.", query, re.I)):
        raise ValueError("Markasız kategori sorgusunda hedef markanın adı veya web adresi bulunamaz. Doğrudan marka sorusunu marka bilinirliği türüyle kaydedin.")
    if kind == "brand_awareness" and not mentioned:
        raise ValueError("Marka bilinirliği sorgusu bu sitenin markasını veya alan adını açıkça sormalıdır.")
    clean = {"query": query, "label": _text(value.get("label") or query[:100], "Sorgu etiketi", maximum=120)}
    identifier, stamp = probe_id or uuid.uuid4().hex, now()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        if not probe_id and con.execute("SELECT count(*) FROM visibility_probes WHERE site_id=?", (site_id,)).fetchone()[0] >= 20:
            raise ValueError("Bir site için en fazla yirmi görünürlük sorusu saklanabilir.")
        con.execute("INSERT INTO visibility_probes(id,site_id,kind,enabled,data,created_at,updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,enabled=excluded.enabled,data=excluded.data,updated_at=excluded.updated_at", (identifier, site_id, kind, int(value.get("enabled", True)), dump(clean), old["createdAt"] if old else stamp, stamp))
        con.execute("UPDATE visibility_configs SET version=version+1,updated_at=? WHERE site_id=?", (stamp, site_id))
        _cancel_queued(con, site_id)
    return next(probe for probe in list_probes(site_id) if probe["id"] == identifier)


def delete_probe(site_id, probe_id):
    config = get_config(site_id)
    if not any(probe["id"] == probe_id for probe in list_probes(site_id)):
        raise ValueError("Görünürlük sorgusu bu web sitesinde bulunamadı.")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        con.execute("DELETE FROM visibility_probes WHERE site_id=? AND id=?", (site_id, probe_id))
        clean = {key: config[key] for key in ("enabled", "runHour", "queryIds", "modelRoutes")}
        clean["queryIds"] = [identifier for identifier in clean["queryIds"] if identifier != probe_id]
        con.execute("UPDATE visibility_configs SET data=?,version=version+1,updated_at=? WHERE site_id=?", (dump(clean), now(), site_id))
        _cancel_queued(con, site_id)
    return {"ok": True}


def _effective_routes(site_id, config):
    if config["modelRoutes"]:
        return config["modelRoutes"]
    chain, _ = providers._route("research", site_id, None)
    result = []
    for provider, model, provider_id in chain[:MAX_ROUTES]:
        selected = model or (provider or {}).get("model")
        if selected:
            result.append({"id": "inherited-" + hashlib.sha256((provider_id + selected).encode()).hexdigest()[:16], "models": [{"providerId": provider_id, "model": selected}], "webSearch": False})
    return result


def _selected_probes(site_id, config):
    probes = list_probes(site_id)
    wanted = config["queryIds"]
    # An explicit empty selection must let the user deselect every question.
    return [probe for probe in probes if probe["enabled"] and probe["id"] in wanted][:MAX_QUERIES]


def suggested_probes(site_id):
    from . import engine, topic_strategy
    site, result, seen = _site(site_id), [], set()
    # The same current, own-origin evidence used by editorial work also covers
    # real service catalogues. A service business need not masquerade as a shop
    # with product-category rows to obtain neutral measurement questions.
    clusters,pool,_ = topic_strategy._clusters(site,engine.inventory(site_id))
    # Preserve the existing authoritative sitemap-category contract even when
    # a storefront's generic HTML extractor calls that collection a page.
    for page in pool:
        if (page.get("meta") or {}).get("sitemapRole")=="category" and not any(page["url"] in {value["url"] for value in cluster["pages"]} for cluster in clusters):
            clusters.append({"name":topic_strategy._label(page),"kind":"category_page","pages":[page]})
    for cluster in clusters:
        if cluster["kind"] not in ("category_page","catalogue_category","service","scoped_service"):
            continue
        title = cluster["name"].strip()
        if not 4 <= len(title) <= 100 or _mentions(title, _brand_aliases(site)) or re.search(r"\d|https?://", title):
            continue
        if _normalize(title) in seen:
            continue
        seen.add(_normalize(title))
        service = cluster["kind"] in ("service","scoped_service")
        query = title + (" hizmeti için hangi sağlayıcıları değerlendirebilirim? Seçenekleri ve gerçekten kullandığın kaynakları açıkla." if service else " alanında hangi mağaza veya sağlayıcıları araştırabilirim? Varsa gerçekten kullandığın kaynakları belirt.")
        result.append({"query":query,"kind":"category_recommendation","label":title,"source":{"url":cluster["pages"][0]["url"],"title":title,"kind":"service" if service else "category"},"reviewRequired":True})
        if len(result) >= 4:
            break
    return result


def queue_run(site_id, *, operation_id=None, daily=False):
    config, site = get_config(site_id), _site(site_id)
    probes, routes = _selected_probes(site_id, config), _effective_routes(site_id, config)
    if daily and not config["enabled"]:
        return {"status": "disabled", "operationId": None}
    if not probes or not routes:
        return {"status": "needs_config", "operationId": None, "message": "En az bir etkin sorgu ve kullanılabilir model sırası seçin."}
    if operation_id is not None:
        operation_id = _text(operation_id, "İşlem kimliği", maximum=120)
    day, _, _ = _day(site)
    operation_key = "daily:" + day if daily else "manual:" + hashlib.sha256((operation_id or uuid.uuid4().hex).encode()).hexdigest()
    stamp, identifier = now(), uuid.uuid4().hex
    snapshot = {"site": {"id": site_id, "url": site["url"], "name": site.get("name", ""), "aliases": _brand_aliases(site), "timezone": site.get("timezone", "Europe/Istanbul")}, "configVersion": config["version"], "probes": probes, "modelRoutes": routes, "localDate": day, "trigger": "daily" if daily else "manual", "limitations": LIMITATIONS}
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        if daily:
            # Retain every cancelled snapshot, while allowing a reviewed config
            # to replace one that never reserved or sent a model API attempt.
            # Any attempted/completed sibling fences off further daily runs.
            siblings = con.execute("SELECT r.id,r.status,(SELECT count(*) FROM visibility_attempts a WHERE a.run_id=r.id) attempt_count FROM visibility_runs r WHERE r.site_id=? AND (r.operation_key=? OR r.operation_key GLOB ?) ORDER BY r.created_at DESC,r.id DESC", (site_id, operation_key, operation_key + ":replacement:*")).fetchall()
            previous = next((row for row in siblings if row["status"] != "cancelled" or row["attempt_count"]), None)
            if siblings and previous is None:
                operation_key += ":replacement:" + identifier
        else:
            previous = con.execute("SELECT id,status FROM visibility_runs WHERE site_id=? AND operation_key=?", (site_id, operation_key)).fetchone()
        if not previous:
            previous = con.execute("SELECT id,status FROM visibility_runs WHERE site_id=? AND status IN ('queued','running') ORDER BY created_at LIMIT 1", (site_id,)).fetchone()
        if previous:
            return {"operationId": previous["id"], "status": previous["status"], "duplicate": True}
        con.execute("INSERT INTO visibility_runs(id,site_id,operation_key,status,data,created_at) VALUES(?,?,?,?,?,?)", (identifier, site_id, operation_key, "queued", dump(snapshot), stamp))
        con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,due_at,created_at) VALUES(?,?,?,?,?,?,?)", (uuid.uuid4().hex, site_id, "visibility", identifier, "queued", time.time(), stamp))
    return {"operationId": identifier, "status": "queued", "duplicate": False}


def queue_due(site_id):
    config, site = get_config(site_id), _site(site_id)
    if not config["enabled"] or datetime.now(ZoneInfo(site.get("timezone", "Europe/Istanbul"))).hour < config["runHour"]:
        return {"status": "not_due", "operationId": None}
    return queue_run(site_id, daily=True)


def _prompt(probe):
    # Target identity is deliberately absent; matching occurs only after return.
    system = "Kullanıcının ürün veya hizmet araştırması sorusunu yanıtla. Bildiğin uygun seçenekleri gerekçeleriyle açıkla; bilmediğin firmayı, deneyimi veya kaynağı uydurma. Gerçekten kullandığın kaynaklar varsa bağlantılarını ver. Web aracı çalışmadıysa güncel web araştırması yaptığını söyleme. Belirsiz bilgiyi açıkça belirt. Kısa ve anlaşılır Türkçe yanıt ver."
    return [{"role": "system", "content": system}, {"role": "user", "content": probe["query"]}]


def _redact(value, secrets):
    if isinstance(value, dict):
        return {key: "[redacted]" if re.sub(r"[^a-z]", "", str(key).casefold()) in {"authorization", "apikey", "secret", "clientsecret", "password", "token", "idtoken", "accesstoken", "refreshtoken", "credentials", "cookie", "setcookie"} else _redact(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret:
                value = value.replace(secret, "[redacted]")
    return value


def _answer(response):
    if not isinstance(response, dict):
        raise ValueError("Model API'si geçerli bir yanıt nesnesi döndürmedi.")
    if response.get("status") == "incomplete":
        raise ValueError("Model yanıtı tamamlanmadı; görünürlük sıfır sayılmadı.")
    choices = response.get("choices")
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        if choices[0].get("finish_reason") in ("length", "content_filter"):
            raise ValueError("Model yanıtı kesildi veya filtrelendi; ölçüm tamamlanmadı.")
        text = choices[0].get("message", {}).get("content")
    else:
        text = "\n".join(block.get("text", "") for item in response.get("output", []) if isinstance(item, dict) and item.get("type") == "message" for block in item.get("content", []) if isinstance(block, dict) and block.get("type") == "output_text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Model boş yanıt döndürdü; görünürlük sıfır sayılmadı.")
    if len(text.encode("utf-8")) > 60_000:
        raise ValueError("Model yanıtı ölçüm sınırını aşıyor.")
    return text


def _url_identity(url):
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))


def _evidence(response, answer, site, *, native, deadline):
    linked = list(dict.fromkeys(re.findall(r"https?://[^\s<>\]\[\"']+", answer)))
    linked = [url.rstrip(".,;:!?)") for url in linked][:20]
    candidates, retrieved = [], []
    if native:
        candidates = providers._web_evidence(response)
        retrieved = providers._retrieve_web_sources(candidates, min(deadline, time.monotonic() + 10), 3)
        for item in response.get("output", []):
            if isinstance(item, dict) and item.get("type") == "message":
                for block in item.get("content", []):
                    if isinstance(block, dict):
                        for annotation in block.get("annotations", []):
                            if isinstance(annotation, dict) and annotation.get("type") == "url_citation":
                                value = annotation.get("url_citation", annotation)
                                if isinstance(value, dict) and isinstance(value.get("url"), str):
                                    linked.append(value["url"])
    verified = {_url_identity(source["url"]): source for source in retrieved}
    urls = list(dict.fromkeys(linked + [candidate["url"] for candidate in candidates]))[:20]
    citations, same_domain = [], []
    for url in urls:
        try:
            # Record public HTTP links as ungrounded answer evidence too; the
            # independent source fetcher still requires HTTPS before retrieval.
            validate_url(url)
            identity = _url_identity(url)
        except (ValueError, TypeError):
            continue
        source = verified.get(identity)
        referenced = url in linked
        citations.append({"url": url, "referencedInAnswer": referenced, "verification": "native_web_verified" if source else "ungrounded", "retrievedAt": source.get("retrievedAt") if source else None, "sourceExcerpt": source.get("text", "")[:1000] if source else None})
        if referenced and _host(url) == _host(site["url"]):
            same_domain.append(url)
    return {"brandMentioned": bool(_mentions(answer, site["aliases"])), "matchedBrandAliases": _mentions(answer, site["aliases"]), "sameDomainLinkedUrls": same_domain, "citations": citations, "nativeWebExecuted": bool(native), "nativeWebVerifiedSources": len(retrieved), "recommendationConfirmed": None}


def _attempt_record(row, full=True):
    data = {**json.loads(row["data"]), "id": row["id"], "status": row["status"], "createdAt": row["created_at"], "finishedAt": row["finished_at"]}
    data["siteCited"] = bool(data.get("sameDomainLinkedUrls")) if row["status"] == "completed" else None
    data["grounding"] = "native_web_verified" if any(item.get("verification") == "native_web_verified" and item.get("referencedInAnswer") for item in data.get("citations", [])) else "ungrounded"
    if full and row["response"]:
        data["apiResponse"] = json.loads(decrypt(row["response"]))
    if not full:
        data.pop("prompt", None)
        if data.get("answer"):
            data["answerExcerpt"] = data.pop("answer")[:300]
    return data


def _reserve(site, run_id, probe, route, index, model, prompt):
    day, start, end = _day(site)
    kind, stamp = "primary" if index == 0 else "fallback", now()
    data = {"probeId": probe["id"], "query": probe["query"], "kind": probe["kind"], "routeId": route["id"], "requestedModel": route["models"][0], "actualModel": model, "prompt": prompt, "protocol": "responses_web_search" if route["webSearch"] else "chat_completions", "localDate": day, "vendorIdentityVerified": False}
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM visibility_attempts WHERE run_id=? AND probe_id=? AND route_id=? AND attempt_index=?", (run_id, probe["id"], route["id"], index)).fetchone()
        if row:
            if row["status"] == "requesting":
                data = json.loads(row["data"])
                data["error"] = "Önceki çağrının sonucu kaydedilemedi. Aynı API çağrısı yeniden gönderilmedi."
                con.execute("UPDATE visibility_attempts SET status='uncertain',data=?,finished_at=? WHERE id=?", (dump(data), stamp, row["id"]))
                row = con.execute("SELECT * FROM visibility_attempts WHERE id=?", (row["id"],)).fetchone()
            return row["id"], _attempt_record(row), False
        count = con.execute("SELECT count(*) FROM visibility_attempts WHERE site_id=? AND reserved=1 AND budget_kind=? AND created_at>=? AND created_at<?", (site["id"], kind, start, end)).fetchone()[0]
        allowed = count < (PRIMARY_LIMIT if index == 0 else FALLBACK_LIMIT)
        identifier, status = uuid.uuid4().hex, "requesting" if allowed else "budget_exhausted"
        if not allowed:
            data["error"] = "Bu sitenin günlük API ölçüm sınırı doldu; ölçülmeyen sonuç sıfır sayılmadı."
        con.execute("INSERT INTO visibility_attempts(id,site_id,run_id,probe_id,route_id,attempt_index,budget_kind,reserved,status,data,created_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (identifier, site["id"], run_id, probe["id"], route["id"], index, kind, int(allowed), status, dump(data), stamp, None if allowed else stamp))
    return identifier, data, allowed


def _finish_attempt(identifier, status, data, response=None, *, release_budget=False):
    encrypted = encrypt(dump(response)) if response is not None else ""
    with db() as con:
        con.execute("UPDATE visibility_attempts SET status=?,data=?,response=?,finished_at=? WHERE id=?", (status, dump(data), encrypted, now(), identifier))
        if release_budget:
            con.execute("UPDATE visibility_attempts SET reserved=0 WHERE id=?", (identifier,))


def _record_duplicate(site, run_id, probe, route, index, model, prompt):
    stamp = now()
    data = {"probeId": probe["id"], "query": probe["query"], "kind": probe["kind"], "routeId": route["id"], "requestedModel": route["models"][0], "actualModel": model, "prompt": prompt, "vendorIdentityVerified": False, "error": "Bu gerçek model aynı sorguda zaten ölçüldü; ikinci bağımsız gözlem sayılmadı."}
    with db() as con:
        con.execute("INSERT INTO visibility_attempts(id,site_id,run_id,probe_id,route_id,attempt_index,reserved,status,data,created_at,finished_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(run_id,probe_id,route_id,attempt_index) DO NOTHING", (uuid.uuid4().hex, site["id"], run_id, probe["id"], route["id"], index, 0, "duplicate_actual", dump(data), stamp, stamp))


def run_for_site(site_id, operation_id=None):
    """Worker hook. A recorded API attempt is never blindly repeated on restart."""
    init_schema()
    _site(site_id)
    if operation_id is None:
        queued = queue_run(site_id, daily=True)
        operation_id = queued.get("operationId")
        if not operation_id:
            return queued
    finished = False
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT * FROM visibility_runs WHERE site_id=? AND id=?", (site_id, operation_id)).fetchone()
        if not row:
            raise ValueError("Görünürlük işlemi bu web sitesinde bulunamadı.")
        if row["status"] not in ("queued", "running"):
            finished = True
        elif row["status"] == "running" and row["lease_until"] > time.time():
            raise VisibilityPending("Görünürlük işlemi sürüyor; aynı API çağrısı tekrar gönderilmedi.")
        if not finished:
            snapshot = json.loads(row["data"])
            con.execute("UPDATE visibility_runs SET status='running',started_at=COALESCE(started_at,?),lease_until=? WHERE id=?", (now(), time.time() + RUN_SECONDS + 60, operation_id))
    if finished:
        return get_run(site_id, operation_id)
    deadline = time.monotonic() + RUN_SECONDS
    site, used = snapshot["site"], {}
    for probe in snapshot["probes"]:
        # A snapshot remains classified correctly even if a later edit changed a probe.
        prompt = _prompt(probe)
        used[probe["id"]] = set()
        for route in snapshot["modelRoutes"]:
            for index, model in enumerate(route["models"]):
                key = (model["providerId"], model["model"])
                if key in used[probe["id"]]:
                    _record_duplicate(site, operation_id, probe, route, index, model, prompt)
                    break
                identifier, data, send = _reserve(site, operation_id, probe, route, index, model, prompt)
                if not send:
                    if data.get("status") == "completed":
                        actual = data.get("actualModel", model)
                        used[probe["id"]].add((actual["providerId"], actual["model"]))
                        break
                    if data.get("status") == "duplicate_actual":
                        break
                    continue
                provider, response, started, sent = None, None, time.monotonic(), False
                try:
                    if time.monotonic() + 2 >= deadline:
                        raise providers.ProviderConfigurationError("Ölçüm süresi doldu; kalan sorgular ölçülmedi.")
                    provider = providers._get(model["providerId"], internal=True)
                    if not provider.get("enabled", True) or not provider.get("_apiKey"):
                        raise providers.ProviderConfigurationError("Seçilen sağlayıcı kapalı veya anahtarı eksik.")
                    data.update(providerName=provider["name"], apiBaseUrl=provider["baseUrl"], apiEndpoint=providers.normalize_base_url(provider["baseUrl"]) + ("/responses" if route["webSearch"] else "/chat/completions"))
                    timeout = min(60, max(1, deadline - time.monotonic()))
                    sent = True
                    if route["webSearch"]:
                        response = json_request(providers.normalize_base_url(provider["baseUrl"]) + "/responses", {"model": model["model"], "input": prompt, "tools": [{"type": "web_search"}], "tool_choice": "required", "include": ["web_search_call.action.sources"], "max_output_tokens": 1800, "store": False}, {"Authorization": "Bearer " + provider["_apiKey"]}, timeout=timeout)
                    else:
                        response = providers._completion(provider, model["model"], prompt, 0, 1800, timeout)
                    safe_response = _redact(response, [provider["_apiKey"]])
                    if len(dump(safe_response).encode("utf-8")) > RAW_RESPONSE_BYTES:
                        raise ValueError("API yanıtı kayıt sınırını aştı; ölçüm tamamlanmadı.")
                    answer = _answer(safe_response)
                    response_model = safe_response.get("model")
                    actual = {"providerId": model["providerId"], "model": response_model if isinstance(response_model, str) and response_model.strip() else model["model"]}
                    actual_key = (actual["providerId"], actual["model"])
                    data.update(answer=answer, responseModel=response_model, attemptedModel=model, actualModel=actual, observedAt=now())
                    data.update(_evidence(safe_response, answer, site, native=route["webSearch"], deadline=deadline))
                    data["trace"] = providers._record_attempt(provider, model["model"], response=response, started=started)
                    duplicate = actual_key in used[probe["id"]]
                    if duplicate:
                        data["error"] = "API'nin bildirdiği gerçek model aynı sorguda zaten ölçüldü; ikinci bağımsız gözlem sayılmadı."
                    _finish_attempt(identifier, "duplicate_actual" if duplicate else "completed", data, safe_response)
                    used[probe["id"]].add(actual_key)
                    break
                except Exception as exc:
                    # Provider payload/exception strings can contain API keys.
                    error_class, message = providers._error(exc)
                    data.update(error=message, errorClass=error_class)
                    if provider and sent:
                        data["trace"] = providers._record_attempt(provider, model["model"], exc=exc, started=started)
                    safe_response = _redact(response, [provider.get("_apiKey", "")] if provider else []) if response is not None else None
                    if safe_response is not None and len(dump(safe_response).encode("utf-8")) > RAW_RESPONSE_BYTES:
                        safe_response = {"responseStored": False, "responseHash": hashlib.sha256(dump(safe_response).encode()).hexdigest(), "reason": "response_too_large"}
                    _finish_attempt(identifier, "failed" if sent else "unavailable", data, safe_response, release_budget=not sent)
    with db() as con:
        rows = con.execute("SELECT status FROM visibility_attempts WHERE run_id=?", (operation_id,)).fetchall()
        completed = sum(row["status"] == "completed" for row in rows)
        expected = len(snapshot["probes"]) * len(snapshot["modelRoutes"])
        status = "completed" if completed == expected else "partial" if completed else "unavailable"
        con.execute("UPDATE visibility_runs SET status=?,finished_at=?,lease_until=0 WHERE id=?", (status, now(), operation_id))
    return get_run(site_id, operation_id)


def get_run(site_id, operation_id, full=True):
    init_schema()
    _site(site_id)
    with db() as con:
        row = con.execute("SELECT * FROM visibility_runs WHERE site_id=? AND id=?", (site_id, operation_id)).fetchone()
        if not row:
            raise ValueError("Görünürlük işlemi bu web sitesinde bulunamadı.")
        attempts = con.execute("SELECT * FROM visibility_attempts WHERE site_id=? AND run_id=? ORDER BY created_at,id", (site_id, operation_id)).fetchall()
    records = [_attempt_record(attempt, full=full) for attempt in attempts]
    return {**json.loads(row["data"]), "id": row["id"], "operationId": row["id"], "status": row["status"], "createdAt": row["created_at"], "startedAt": row["started_at"], "finishedAt": row["finished_at"], "attempts": records, "observations": records}


def _summary(run):
    result = {"state": run["status"] if run else "not_measured", "observedAt": run.get("finishedAt") if run else None}
    for kind in sorted(KINDS):
        observations, used = [], set()
        for attempt in run.get("attempts", []) if run else []:
            key = (attempt["probeId"], attempt["actualModel"]["providerId"], attempt["actualModel"]["model"])
            if attempt["status"] == "completed" and attempt["kind"] == kind and key not in used:
                used.add(key)
                observations.append(attempt)
        result[kind] = {"completedObservations": len(observations), "brandMentions": sum(bool(attempt.get("brandMentioned")) for attempt in observations) if observations else None, "sameDomainLinks": sum(bool(attempt.get("sameDomainLinkedUrls")) for attempt in observations) if observations else None, "nativeWebVerifiedObservations": sum(bool(attempt.get("nativeWebVerifiedSources")) for attempt in observations) if observations else None}
    # The compact UI metrics are exclusively brand-blind category observations.
    # A question explicitly naming the brand cannot improve these counts.
    category = result["category_recommendation"]
    result.update(observations=category["completedObservations"], mentions=category["brandMentions"], citations=category["sameDomainLinks"], groundedObservations=category["nativeWebVerifiedObservations"], metricKind="category_recommendation")
    return result


def get_report(site_id):
    config = get_config(site_id)
    with db() as con:
        rows = con.execute("SELECT id FROM visibility_runs WHERE site_id=? ORDER BY created_at DESC LIMIT 20", (site_id,)).fetchall()
    runs = [get_run(site_id, row["id"], full=False) for row in rows]
    latest = get_run(site_id, rows[0]["id"]) if rows else None
    selected = _selected_probes(site_id, config)
    routes = _effective_routes(site_id, config)
    state = "needs_queries" if not selected else "needs_models" if not routes else "ready" if config["enabled"] else "disabled"
    site = _site(site_id)
    _, start, end = _day(site)
    with db() as con:
        counts = {row["budget_kind"]: row["n"] for row in con.execute("SELECT budget_kind,count(*) n FROM visibility_attempts WHERE site_id=? AND reserved=1 AND created_at>=? AND created_at<? GROUP BY budget_kind", (site_id, start, end))}
    return {"siteId": site_id, "config": config, "probes": list_probes(site_id), "suggestedProbes": suggested_probes(site_id), "effectiveModelRoutes": routes, "selectedProbeIds": [probe["id"] for probe in selected], "availability": {"state": state}, "runs": runs, "summary": _summary(latest), "lastRun": latest, "budget": {"primaryUsed": counts.get("primary", 0), "fallbackUsed": counts.get("fallback", 0), "primaryLimit": PRIMARY_LIMIT, "fallbackLimit": FALLBACK_LIMIT}, "limitations": LIMITATIONS}
