"""Tenant-only portable exports and lossless, bounded history compaction.

Integration: init_schema(); queue_due(site_id) -> jobs.kind project_maintenance;
execute_job(site_id, ref_id). No content, source, revision or job is deleted.

Run global_maintenance() periodically/startup to clean expired, owned export
directories after crashes. ExportBundle.chunks()/cleanup() clean normal exits.
GET /api/sites/{id}/data reports logical column bytes, never physical savings;
PATCH /data/config accepts DEFAULT_CONFIG keys; GET /data/export streams a
bounded secret-free ZIP; GET /data/runs/{run_id} restores archived step detail.
Daily maintenance is deduplicated per UTC date. Archives are encrypted with the
existing master key, zlib-compressed, SHA256 checked and never auto-deleted.
"""
import base64
import csv
import hashlib
import io
import json
import os
import re
import shutil
import time
import uuid
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from .db import db, dump, now
from .security import decrypt, encrypt

MIB = 1024 * 1024
EXPORT_MAX_BYTES = 128 * MIB
EXPORT_SECONDS = 60
EXPORT_DOWNLOAD_SECONDS = 600
MAX_RECORD_BYTES = 8 * MIB
MAX_ACTIVE_EXPORTS = 2
EXPORT_MAX_FILES = 20_000
DEFAULT_CONFIG = {"enabled": True, "verboseDays": 90, "maxRecordsPerRun": 50, "archiveLimitMiB": 128, "warningLimitMiB": 512}
TERMINAL = ("completed", "failed", "error", "cancelled", "waiting_config", "skipped")
LIMITATIONS = [
    "Boyutlar SQLite sütun değerlerinin bayt toplamı tahminidir; indeks, boş sayfa ve ortak veritabanı dosyasının fiziksel boyutu değildir.",
    "Eski ayrıntılar kayıpsız ve şifreli sıkıştırılır. İçerik, kaynak kanıtı, teknik geri alma kaydı ve aktif iş silinmez; ortak veritabanına VACUUM uygulanmaz.",
    "Arşiv sınırı dolduğunda yeni sıkıştırma durur; zorunlu verileri silerek yapay bir alan sınırı sağlanmaz. Yayınlar büyüdükçe toplam veri büyüyebilir.",
    "Dışa aktarım yalnız bu projenin verisini içerir. Giriş, bağlantı ve API anahtarları, OAuth kayıtları ve sağlayıcının ham API yanıtları aktarılmaz.",
]

# Columns are explicit. New schemas/columns must opt in; credential tables never do.
EXPORT_TABLES = {
    "sites": ("id", "data", "created_at"),
    "inventory": ("id", "site_id", "url", "data", "hash", "first_seen", "last_seen"),
    "inventory_tracking": ("site_id", "started_at"),
    "inventory_source_states": ("site_id", "url", "source", "signature", "first_seen", "last_seen"),
    "inventory_events": ("id", "site_id", "inventory_id", "url", "event", "source", "data", "detected_at"),
    "crawl_frontier": ("site_id", "url", "kind", "role", "depth", "first_seen", "last_attempt", "last_success", "last_error"),
    "catalog_sync_state": ("site_id", "source", "snapshot", "data", "updated_at"),
    "catalog_sync_seen": ("site_id", "source", "snapshot", "url", "scope"),
    "contents": ("id", "site_id", "status", "type", "data", "body_hash", "scheduled_at", "created_at", "updated_at", "published_at", "published_url", "publish_attempts", "last_error", "approved_at"),
    "runs": ("id", "site_id", "kind", "status", "steps", "result", "error", "created_at", "started_at", "finished_at"),
    "jobs": ("id", "site_id", "kind", "ref_id", "status", "attempts", "due_at", "last_error", "created_at"),
    "activities": ("id", "site_id", "title", "detail", "kind", "created_at"),
    "schedules": ("site_id", "last_date"),
    "automation_slots": ("site_id", "local_date", "hour", "timezone", "scheduled_at", "state", "run_id", "content_id", "recorded_at"),
    "publication_reservations": ("content_id", "site_id", "reserved_at", "local_date", "timezone"),
    "ikas_publications": ("site_id", "publication_key", "payload_hash", "data", "status", "created_at", "updated_at"),
    "technical_config": ("site_id", "data"),
    "technical_runs": ("id", "site_id", "mode", "status", "data", "started_at", "finished_at"),
    "technical_candidates": ("id", "site_id", "target_key", "status", "data", "created_at", "updated_at"),
    "technical_revisions": ("id", "site_id", "candidate_id", "status", "data", "created_at", "updated_at"),
    "technical_tasks": ("id", "site_id", "mode", "data", "status", "created_at", "updated_at"),
    "technical_checks": ("site_id", "target_key", "checked_at"),
    "technical_daily": ("site_id", "day"),
    "visibility_configs": ("site_id", "data", "version", "updated_at"),
    "visibility_probes": ("id", "site_id", "kind", "enabled", "data", "created_at", "updated_at"),
    "visibility_runs": ("id", "site_id", "operation_key", "status", "data", "created_at", "started_at", "finished_at"),
    "visibility_attempts": ("id", "site_id", "run_id", "probe_id", "route_id", "attempt_index", "budget_kind", "reserved", "status", "data", "created_at", "finished_at"),
    "sem_campaigns": ("id", "site_id", "data", "state", "origin", "operator_edited", "created_at", "updated_at"),
    "google_sc_snapshots": ("site_id", "data", "synced_at"),
    "google_sc_requests": ("id", "site_id", "payload", "status", "error", "created_at"),
    "google_sc_inspections": ("site_id", "url", "data", "checked_at"),
    "google_daily": ("site_id", "kind", "local_date", "ref_id"),
    "autonomy_states": ("site_id", "data", "next_check", "updated_at"),
    "autonomy_failures": ("job_id", "site_id", "kind", "ref_id", "error_class", "recorded_at"),
    "autonomy_recoveries": ("site_id", "local_date", "job_id", "recovered_at"),
    "editorial_corrections": ("id", "site_id", "content_id", "request_key", "status", "data", "before_data", "after_data", "created_at", "updated_at"),
    "performance_daily": ("site_id", "url", "day", "views", "engaged_reads", "active_seconds", "first_at", "last_at"),
    "performance_installations": ("site_id", "url", "first_event_at", "last_event_at"),
    "performance_click_installations": ("site_id", "url", "first_event_at", "last_event_at"),
    "performance_click_daily": ("site_id", "url", "day", "eligible_views", "link_clicks", "clicking_sessions", "scroll_sum", "first_at", "last_at"),
    "performance_link_daily": ("site_id", "url", "target_url", "day", "title", "kind", "clicks", "clicking_sessions", "last_at"),
    "performance_queries": ("id", "site_id", "query", "country", "device", "created_at"),
    "performance_sc_history": ("id", "site_id", "data", "synced_at"),
    "performance_rank_daily": ("site_id", "local_date", "data"),
    "performance_file_installs": ("id", "site_id", "content_id", "request_key", "status", "data", "before_data", "after_html", "created_at", "updated_at"),
    "topic_strategy_config": ("site_id", "data", "updated_at"),
    "editorial_topics": ("id", "site_id", "topic_key", "intent", "cluster", "state", "data", "created_at", "updated_at"),
    "editorial_topic_reservations": ("site_id", "run_id", "topic_id", "state", "data", "content_id", "created_at", "updated_at"),
    "project_data_config": ("site_id", "data", "updated_at"),
    "project_data_maintenance": ("id", "site_id", "day", "status", "data", "created_at", "finished_at"),
    "ai_discovery_configs": ("site_id", "data", "version", "updated_at"),
    "ai_discovery_states": ("site_id", "data", "next_check", "updated_at"),
    "ai_discovery_urls": ("site_id", "url", "content_hash", "state", "http_status", "last_submitted_at"),
    "ai_discovery_daily": ("site_id", "day", "url_count", "batch_count"),
}
JSON_COLUMNS = {"data", "steps", "result", "detail", "payload", "signature", "before_data", "after_data"}
FORBIDDEN = re.compile(r"secret|password|credential|authorization|cookie|oauth|session|apikey|privatekey|signingkey|trackingkey|clientid|token|signature|databaseurl|connectionstring|(?:tavily|firecrawl|openai|gemini|anthropic)key", re.I)
RAW_KEYS = {"apiresponse", "rawresponse", "response", "raw", "headers", "requestheaders", "env", "auth", "key", "dsn"}


class ExportLimitError(ValueError):
    pass


class ExportBusy(ValueError):
    pass


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS project_data_config(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS project_data_archives(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,run_id TEXT NOT NULL UNIQUE REFERENCES runs(id) ON DELETE CASCADE,payload TEXT NOT NULL,sha256 TEXT NOT NULL,original_bytes INTEGER NOT NULL,stored_bytes INTEGER NOT NULL,summary_bytes INTEGER NOT NULL,created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS project_data_archive_site ON project_data_archives(site_id,created_at);
        CREATE TABLE IF NOT EXISTS project_data_maintenance(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,day TEXT NOT NULL,status TEXT NOT NULL,data TEXT NOT NULL DEFAULT '{}',created_at TEXT NOT NULL,finished_at TEXT,UNIQUE(site_id,day));
        CREATE TABLE IF NOT EXISTS project_data_export_leases(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,id TEXT NOT NULL,expires REAL NOT NULL);
        """)


def _site(con, site_id):
    row = con.execute("SELECT id,data,created_at FROM sites WHERE id=?", (site_id,)).fetchone()
    if not row:
        raise ValueError("Proje bulunamadı.")
    return row


def _tables(con):
    return {row["name"] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def get_config(site_id):
    init_schema()
    with db() as con:
        _site(con, site_id)
        row = con.execute("SELECT data FROM project_data_config WHERE site_id=?", (site_id,)).fetchone()
    return {**DEFAULT_CONFIG, **(json.loads(row["data"]) if row else {})}


def configure(site_id, payload):
    config = get_config(site_id)
    if not isinstance(payload, dict) or set(payload) - set(DEFAULT_CONFIG):
        raise ValueError("Desteklenmeyen veri saklama ayarı.")
    for key, value in payload.items():
        if key == "enabled":
            valid = isinstance(value, bool)
        elif key == "verboseDays":
            valid = type(value) is int and value in (60, 90, 180, 365)
        else:
            low, high = {"maxRecordsPerRun": (1, 100), "archiveLimitMiB": (16, 512), "warningLimitMiB": (64, 4096)}[key]
            valid = type(value) is int and low <= value <= high
        if not valid:
            raise ValueError("Veri saklama değeri izin verilen sınırlar dışında.")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        existing = con.execute("SELECT data FROM project_data_config WHERE site_id=?", (site_id,)).fetchone()
        config = {**DEFAULT_CONFIG, **(json.loads(existing["data"]) if existing else {}), **payload}
        con.execute("INSERT INTO project_data_config VALUES(?,?,?) ON CONFLICT(site_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at", (site_id, dump(config), now()))
    return config


def report(site_id):
    config = get_config(site_id)
    with db() as con:
        present = _tables(con)
        counts = []
        for table in [*EXPORT_TABLES, "project_data_archives", "google_integrations", "google_oauth_states"]:
            if table not in present:
                continue
            columns = [row["name"] for row in con.execute(f'PRAGMA table_info("{table}")')]
            where = "id" if table == "sites" else "site_id"
            expression = "+".join(f'COALESCE(length(CAST("{column}" AS BLOB)),0)' for column in columns)
            row = con.execute(f'SELECT count(*) n,COALESCE(sum({expression}),0) bytes FROM "{table}" WHERE "{where}"=?', (site_id,)).fetchone()
            counts.append({"name": table, "count": row["n"], "estimatedBytes": row["bytes"]})
        last = con.execute("SELECT * FROM project_data_maintenance WHERE site_id=? ORDER BY created_at DESC,id DESC LIMIT 1", (site_id,)).fetchone()
        archived = con.execute("SELECT count(*) n,COALESCE(sum(original_bytes),0) original,COALESCE(sum(stored_bytes+summary_bytes),0) retained FROM project_data_archives WHERE site_id=?", (site_id,)).fetchone()
    total = sum(table["estimatedBytes"] for table in counts)
    maintenance = {**json.loads(last["data"]), "id": last["id"], "status": last["status"], "createdAt": last["created_at"], "finishedAt": last["finished_at"]} if last else None
    return {"siteId": site_id, "config": config, "storage": {"logicalBytesEstimate": total, "tables": counts, "estimateMethod": "sum_of_sqlite_column_value_bytes_excluding_indexes_and_free_pages", "warningExceeded": total > config["warningLimitMiB"] * MIB, "archivedRuns": archived["n"], "historyPayloadBytesSaved": max(0, archived["original"] - archived["retained"]), "physicalBytesReclaimed": None}, "lastMaintenance": maintenance, "limits": {"exportBytes": EXPORT_MAX_BYTES, "exportFiles": EXPORT_MAX_FILES, "exportBuildSeconds": EXPORT_SECONDS, "exportDownloadSeconds": EXPORT_DOWNLOAD_SECONDS, "minimumVerboseBytes": 16 * 1024, "maxRecordBytes": MAX_RECORD_BYTES}, "limitations": LIMITATIONS}


def _secret_values(con, site_id):
    """Only server-local scrubbing; these values never enter a snapshot/log/response."""
    values = [os.getenv("SEO_MASTER_KEY", "")]
    present = _tables(con)
    encrypted = list(json.loads(con.execute("SELECT secrets FROM sites WHERE id=?", (site_id,)).fetchone()[0]).values())
    if "ai_providers" in present:
        encrypted += [row[0] for row in con.execute("SELECT secret FROM ai_providers")]
    if "google_integrations" in present:
        row = con.execute("SELECT secrets FROM google_integrations WHERE site_id=?", (site_id,)).fetchone()
        if row:
            encrypted += list(json.loads(row[0]).values())
    if "performance_config" in present:
        row = con.execute("SELECT secret FROM performance_config WHERE site_id=?", (site_id,)).fetchone()
        if row:
            encrypted.append(row[0])
    if "settings" in present:
        encrypted += [row[0] for row in con.execute("SELECT value FROM settings WHERE key IN ('aiKey','tavilyKey','firecrawlKey')")]
    for value in encrypted:
        if isinstance(value, str) and value:
            values.append(value)
            try:
                values.append(decrypt(value))
            except Exception:
                pass
    return sorted({value for value in values if isinstance(value, str) and value}, key=len, reverse=True)


def _sensitive_key(key):
    normalized = re.sub(r"[^a-z]", "", str(key).casefold())
    return bool(FORBIDDEN.search(normalized)) or normalized in RAW_KEYS


def _safe_string(value, secrets):
    for secret in secrets:
        value = value.replace(secret, "[redacted]").replace(quote(secret, safe=""), "[redacted]")
    value = re.sub(r"\b(?:Bearer|Basic)\s+[a-zA-Z0-9._~+/=-]+", "[redacted authorization]", value, flags=re.I)
    value = re.sub(r"\b(?:sk-[a-zA-Z0-9_-]{16,}|mcp_[a-zA-Z0-9_-]{24,}|gAAAA[A-Za-z0-9_=-]{60,}|eyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b", "[redacted credential]", value)
    value = re.sub(r"(?i)(api[_-]?key|client[_-]?secret|password|access[_-]?token|refresh[_-]?token|signing[_-]?key|(?:seo[_-]?)?tracking[_-]?key)([\"']?\s*[=:]\s*[\"']?)[^\s\"'<>;,}]+", r"\1\2[redacted]", value)

    def safe_url(match):
        url = match.group(0)
        try:
            parsed = urlsplit(url)
            host = parsed.hostname or ""
            netloc = ("[" + host + "]" if ":" in host else host) + (":" + str(parsed.port) if parsed.port else "")
            query = [(key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True) if not _sensitive_key(key)]
            return urlunsplit((parsed.scheme, netloc, parsed.path, urlencode(query), parsed.fragment))
        except ValueError:
            return "[redacted invalid URL]"
    return re.sub(r"[a-zA-Z][a-zA-Z0-9+.-]*://[^\s<>\"']+", safe_url, value)


def sanitize(value, secrets=(), depth=0):
    if depth > 50:
        return "[nested value omitted]"
    if isinstance(value, dict):
        return {_safe_string(str(key), secrets): sanitize(item, secrets, depth + 1) for key, item in value.items() if not _sensitive_key(key)}
    if isinstance(value, list):
        return [sanitize(item, secrets, depth + 1) for item in value]
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith(("{", "[")):
            try:
                parsed = json.loads(value)
                if isinstance(parsed, (dict, list)):
                    return dump(sanitize(parsed, secrets, depth + 1))
            except (ValueError, RecursionError):
                pass
        return _safe_string(value, secrets)
    return value


def _unarchive(row):
    try:
        if len(row["payload"]) > MAX_RECORD_BYTES * 2:
            raise ValueError("archive_limit")
        packed = base64.b64decode(decrypt(row["payload"]), validate=True)
        decoder = zlib.decompressobj()
        raw = decoder.decompress(packed, MAX_RECORD_BYTES + 1)
        if len(raw) > MAX_RECORD_BYTES or not decoder.eof or len(raw) != row["original_bytes"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise ValueError("archive_integrity")
        return raw.decode("utf-8")
    except Exception:
        raise ValueError("Sıkıştırılmış geçmiş bütünlük kontrolünü geçemedi.") from None


def _restore_run(con, site_id, row):
    result = dict(row)
    oversized = con.execute("SELECT 1 FROM project_data_archives WHERE site_id=? AND run_id=? AND (original_bytes>? OR length(CAST(payload AS BLOB))>?)", (site_id, row["id"], MAX_RECORD_BYTES, MAX_RECORD_BYTES * 2)).fetchone()
    if oversized:
        raise ExportLimitError("Çalışma arşivi tek kayıt sınırını aşıyor.")
    archive = con.execute("SELECT * FROM project_data_archives WHERE site_id=? AND run_id=?", (site_id, row["id"])).fetchone()
    if archive:
        result["steps"] = _unarchive(archive)
        result["archive"] = {"id": archive["id"], "sha256": archive["sha256"], "originalBytes": archive["original_bytes"], "storedBytes": archive["stored_bytes"], "createdAt": archive["created_at"]}
    return result


def _record(row, secrets):
    value = dict(row)
    for key in JSON_COLUMNS & value.keys():
        if isinstance(value[key], str):
            try:
                value[key] = json.loads(value[key])
            except ValueError:
                pass
    # Inventory signatures are comparison hashes, not signing credentials.
    if "signature" in value:
        value["sourceHashes"] = value.pop("signature")
    return sanitize(value, secrets)


def get_run(site_id, run_id):
    init_schema()
    with db() as con:
        _site(con, site_id)
        con.execute("BEGIN")
        if con.execute("SELECT 1 FROM runs WHERE site_id=? AND id=? AND length(CAST(steps AS BLOB))+length(CAST(result AS BLOB))>?", (site_id, run_id, MAX_RECORD_BYTES)).fetchone():
            raise ExportLimitError("Çalışma ayrıntısı tek kayıt sınırını aşıyor.")
        row = con.execute("SELECT * FROM runs WHERE site_id=? AND id=?", (site_id, run_id)).fetchone()
        if not row:
            raise ValueError("Çalışma bu projeye ait değil.")
        return _record(_restore_run(con, site_id, row), _secret_values(con, site_id))


def _step_summary(steps, archive_id, digest, size):
    result = []
    for step in steps[:64]:
        if not isinstance(step, dict):
            continue
        entry = {key: step[key] for key in ("id", "title", "name", "status", "startedAt", "finishedAt") if key in step}
        detail = step.get("detail")
        if isinstance(detail, str):
            try:
                detail = json.loads(detail)
            except ValueError:
                detail = {"summary": detail[:500]}
        info = {"archivedDetail": True, "archiveId": archive_id, "sha256": digest, "originalBytes": size, "summary": "Ayrıntılar kayıpsız sıkıştırıldı; proje veri dışa aktarımı veya ayrıntı uç noktasından alınabilir."}
        if isinstance(detail, dict):
            for key in ("summary", "title", "error", "crawled", "inventoryCount", "wordCount", "changes", "researchMode"):
                if key in detail:
                    info[key] = sanitize(detail[key]) if not isinstance(detail[key], str) else sanitize(detail[key][:1000])
            for key in ("_providerTrace", "providerTrace", "sources", "evidence"):
                if isinstance(detail.get(key), list):
                    items = detail[key][:30]
                    info[key] = [sanitize({field: str(item[field])[:500] if isinstance(item[field], str) else item[field] for field in ("url", "evidenceUrl", "title", "excerpt", "providerId", "model", "name", "status", "message", "durationMs") if field in item}) if isinstance(item, dict) else sanitize(str(item)[:500]) for item in items]
        entry["detail"] = info
        result.append(entry)
    return result


def maintain(site_id, operation_id=None):
    config = get_config(site_id)
    started, deadline = now(), time.monotonic() + 20
    result = {"startedAt": started, "compactedRuns": 0, "originalBytes": 0, "retainedBytes": 0, "historyPayloadBytesSaved": 0, "physicalBytesReclaimed": None, "skippedRecords": 0, "reason": "completed"}
    if not config["enabled"]:
        result["reason"] = "disabled"
        return result
    cutoff = (datetime.now(timezone.utc) - timedelta(days=config["verboseDays"])).isoformat()
    with db() as con:
        ids = [row[0] for row in con.execute("SELECT r.id FROM runs r WHERE r.site_id=? AND r.status IN (" + ",".join("?" for _ in TERMINAL) + ") AND r.finished_at<? AND length(CAST(r.steps AS BLOB)) BETWEEN 16384 AND ? AND NOT EXISTS(SELECT 1 FROM project_data_archives a WHERE a.run_id=r.id) AND NOT EXISTS(SELECT 1 FROM jobs j WHERE j.site_id=r.site_id AND j.ref_id=r.id AND j.status IN ('queued','running')) ORDER BY r.finished_at LIMIT ?", (site_id, *TERMINAL, cutoff, MAX_RECORD_BYTES, config["maxRecordsPerRun"]))]
    for run_id in ids:
        if time.monotonic() >= deadline:
            result["reason"] = "time_limit"
            break
        with db() as con:
            row = con.execute("SELECT steps,status,finished_at FROM runs WHERE site_id=? AND id=?", (site_id, run_id)).fetchone()
        raw = row["steps"].encode("utf-8")
        if len(raw) > MAX_RECORD_BYTES:
            result["skippedRecords"] += 1
            continue
        try:
            steps = json.loads(raw)
        except ValueError:
            result["skippedRecords"] += 1
            continue
        if not isinstance(steps, list):
            result["skippedRecords"] += 1
            continue
        identifier, digest = uuid.uuid4().hex, hashlib.sha256(raw).hexdigest()
        summary = dump(_step_summary(steps, identifier, digest, len(raw)))
        payload = encrypt(base64.b64encode(zlib.compress(raw, 6)).decode())
        retained = len(payload.encode()) + len(summary.encode())
        if retained >= len(raw):
            result["skippedRecords"] += 1
            continue
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            used = con.execute("SELECT COALESCE(sum(stored_bytes),0) FROM project_data_archives WHERE site_id=?", (site_id,)).fetchone()[0]
            if used + len(payload.encode()) > config["archiveLimitMiB"] * MIB:
                result["reason"] = "archive_limit"
                break
            current = con.execute("SELECT steps,status,finished_at FROM runs WHERE site_id=? AND id=?", (site_id, run_id)).fetchone()
            active = con.execute("SELECT 1 FROM jobs WHERE site_id=? AND ref_id=? AND status IN ('queued','running') LIMIT 1", (site_id, run_id)).fetchone()
            if not current or current["steps"] != row["steps"] or current["status"] not in TERMINAL or not current["finished_at"] or current["finished_at"] >= cutoff or active or con.execute("SELECT 1 FROM project_data_archives WHERE run_id=?", (run_id,)).fetchone():
                result["skippedRecords"] += 1
                continue
            con.execute("INSERT INTO project_data_archives VALUES(?,?,?,?,?,?,?,?,?)", (identifier, site_id, run_id, payload, digest, len(raw), len(payload.encode()), len(summary.encode()), now()))
            con.execute("UPDATE runs SET steps=? WHERE site_id=? AND id=?", (summary, site_id, run_id))
        result["compactedRuns"] += 1
        result["originalBytes"] += len(raw)
        result["retainedBytes"] += retained
    result["historyPayloadBytesSaved"] = result["originalBytes"] - result["retainedBytes"]
    result["finishedAt"] = now()
    if operation_id:
        with db() as con:
            con.execute("UPDATE project_data_maintenance SET status='completed',data=?,finished_at=? WHERE id=? AND site_id=?", (dump(result), now(), operation_id, site_id))
    return result


def queue_due(site_id):
    config = get_config(site_id)
    if not config["enabled"]:
        return {"status": "disabled"}
    day, identifier = datetime.now(timezone.utc).date().isoformat(), uuid.uuid4().hex
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        old = con.execute("SELECT id,status FROM project_data_maintenance WHERE site_id=? AND day=?", (site_id, day)).fetchone()
        if old:
            return {"operationId": old["id"], "status": old["status"], "duplicate": True}
        con.execute("INSERT INTO project_data_maintenance(id,site_id,day,status,created_at) VALUES(?,?,?,'queued',?)", (identifier, site_id, day, now()))
        con.execute("INSERT INTO jobs(id,site_id,kind,ref_id,status,due_at,created_at) VALUES(?,?,'project_maintenance',?,'queued',?,?)", (uuid.uuid4().hex, site_id, identifier, time.time(), now()))
    return {"operationId": identifier, "status": "queued", "duplicate": False}


def execute_job(site_id, operation_id):
    init_schema()
    with db() as con:
        row = con.execute("SELECT * FROM project_data_maintenance WHERE id=? AND site_id=?", (operation_id, site_id)).fetchone()
        if not row:
            raise ValueError("Bakım işi bu projeye ait değil.")
        if row["status"] == "completed":
            return json.loads(row["data"])
    result = maintain(site_id, operation_id)
    # Disabled after queuing is still a completed, non-mutating maintenance pass.
    with db() as con:
        con.execute("UPDATE project_data_maintenance SET status='completed',data=?,finished_at=? WHERE id=? AND site_id=?", (dump(result), now(), operation_id, site_id))
    return result


def _export_root():
    # db.DATA_DIR is resolved at runtime, including isolated test workspaces.
    import importlib
    base = importlib.import_module("backend.db").DATA_DIR.resolve()
    root = base / "project-export-tmp"
    if root.is_symlink():
        raise ValueError("Dışa aktarım geçici klasörü bağlantı olamaz.")
    root.mkdir(parents=True, exist_ok=True)
    resolved = root.resolve()
    if resolved.parent != base or resolved.name != "project-export-tmp":
        raise ValueError("Dışa aktarım klasörü proje veri dizininde olmalıdır.")
    return resolved


def _remove_export(identifier):
    root = _export_root()
    original = root / identifier
    target = original.resolve()
    if re.fullmatch(r"[a-f0-9]{32}", identifier) and not original.is_symlink() and target.name == identifier and target.parent == root and target.is_dir():
        shutil.rmtree(target)


def global_maintenance():
    init_schema()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        stale = [row[0] for row in con.execute("SELECT id FROM project_data_export_leases WHERE expires<?", (time.time(),))]
        con.execute("DELETE FROM project_data_export_leases WHERE expires<?", (time.time(),))
        live = {row[0] for row in con.execute("SELECT id FROM project_data_export_leases")}
    root = _export_root()
    for entry in root.iterdir():
        if re.fullmatch(r"[a-f0-9]{32}", entry.name) and entry.name not in live and (entry.name in stale or time.time() - entry.stat().st_mtime > EXPORT_DOWNLOAD_SECONDS + EXPORT_SECONDS + 60):
            _remove_export(entry.name)


class ExportBundle:
    def __init__(self, site_id, identifier, path):
        self.site_id, self.id, self.path = site_id, identifier, path
        self.filename = "site-" + _safe_id(site_id) + "-export.zip"

    def cleanup(self):
        _remove_export(self.id)
        with db() as con:
            con.execute("DELETE FROM project_data_export_leases WHERE site_id=? AND id=?", (self.site_id, self.id))

    def chunks(self):
        deadline = time.monotonic() + EXPORT_DOWNLOAD_SECONDS
        try:
            with self.path.open("rb") as stream:
                while chunk := stream.read(65536):
                    if time.monotonic() > deadline:
                        raise ExportLimitError("Dışa aktarım indirme süresi doldu.")
                    yield chunk
        finally:
            self.cleanup()


def _safe_id(value):
    value = str(value)
    return value if re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", value) else hashlib.sha256(value.encode()).hexdigest()[:24]


def _csv_row(values):
    output = io.StringIO(newline="")
    csv.writer(output).writerow(["'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")) else value for value in values])
    return output.getvalue().encode("utf-8")


def build_export(site_id):
    init_schema()
    global_maintenance()
    identifier, deadline, snapshot_bytes = uuid.uuid4().hex, time.monotonic() + EXPORT_SECONDS, 0
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        _site(con, site_id)
        if con.execute("SELECT 1 FROM project_data_export_leases WHERE site_id=?", (site_id,)).fetchone() or con.execute("SELECT count(*) FROM project_data_export_leases").fetchone()[0] >= MAX_ACTIVE_EXPORTS:
            raise ExportBusy("Başka bir proje dışa aktarımı sürüyor. Tamamlandığında tekrar deneyin.")
        con.execute("INSERT INTO project_data_export_leases VALUES(?,?,?)", (site_id, identifier, time.time() + EXPORT_SECONDS + EXPORT_DOWNLOAD_SECONDS + 60))
    directory = _export_root() / identifier
    bundle = ExportBundle(site_id, identifier, directory / "project.zip")
    manifest = {"format": "ezar-project-export-v1", "siteId": site_id, "snapshotAt": now(), "files": [], "tables": {}, "excluded": ["credentials", "OAuth and sessions", "global providers and settings", "raw provider API responses"], "limitations": LIMITATIONS}
    try:
        directory.mkdir(mode=0o700)
        # WAL read snapshot: no writer lock is held while taking the tenant copy.
        # Sanitized JSONL is bounded and streamed; ZIP generation is outside it.
        with db() as con:
            con.execute("BEGIN")
            _site(con, site_id)
            secrets, present = _secret_values(con, site_id), _tables(con)
            retention_row = con.execute("SELECT data FROM project_data_config WHERE site_id=?", (site_id,)).fetchone()
            retention = {**DEFAULT_CONFIG, **(json.loads(retention_row[0]) if retention_row else {})}
            for table, allowed in EXPORT_TABLES.items():
                if table not in present:
                    continue
                available = {row["name"] for row in con.execute(f'PRAGMA table_info("{table}")')}
                columns = [column for column in allowed if column in available]
                names = ",".join('"' + column + '"' for column in columns)
                where, count = "id" if table == "sites" else "site_id", 0
                size_expression = "+".join(f'COALESCE(length(CAST("{column}" AS BLOB)),0)' for column in columns)
                if con.execute(f'SELECT 1 FROM "{table}" WHERE "{where}"=? AND ({size_expression})>? LIMIT 1', (site_id, MAX_RECORD_BYTES)).fetchone():
                    raise ExportLimitError("Bir proje kaydı8MiB sınırını aşıyor; büyük kayıt belleğe yüklenmedi.")
                with (directory / (table + ".jsonl")).open("wb") as output:
                    for row in con.execute(f'SELECT {names} FROM "{table}" WHERE "{where}"=?', (site_id,)):
                        if time.monotonic() > deadline:
                            raise ExportLimitError("Proje dışa aktarımı süre sınırını aştı.")
                        if table == "runs":
                            row = _restore_run(con, site_id, row)
                        record = _record(row, secrets)
                        line = (dump(record) + "\n").encode("utf-8")
                        snapshot_bytes += len(line)
                        if len(line) > MAX_RECORD_BYTES or snapshot_bytes > EXPORT_MAX_BYTES:
                            raise ExportLimitError("Proje dışa aktarımı128MiB veya tek kayıt8MiB sınırını aştı; eksik ZIP oluşturulmadı.")
                        output.write(line)
                        count += 1
                manifest["tables"][table] = count
        written = 0
        with zipfile.ZipFile(bundle.path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            def write_file(name, chunks):
                nonlocal written
                if len(manifest["files"]) >= EXPORT_MAX_FILES:
                    raise ExportLimitError("Dışa aktarım dosya sayısı sınırını aştı; eksik ZIP indirilmedi.")
                digest, size = hashlib.sha256(), 0
                with archive.open(name, "w") as target:
                    for chunk in chunks:
                        written += len(chunk)
                        if written > EXPORT_MAX_BYTES or time.monotonic() > deadline:
                            raise ExportLimitError("ZIP dışa aktarımı boyut veya süre sınırını aştı; eksik dosya indirilmedi.")
                        target.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                manifest["files"].append({"path": name, "bytes": size, "sha256": digest.hexdigest()})

            def records(table):
                with (directory / (table + ".jsonl")).open(encoding="utf-8") as source:
                    for line in source:
                        yield json.loads(line)

            def json_array(table):
                yield b"["
                for index, row in enumerate(records(table)):
                    yield ("," if index else "").encode() + dump(row).encode("utf-8")
                yield b"]"

            write_file("project.json", [dump(next(records("sites"))).encode("utf-8")])
            write_file("configuration.json", [dump({"retention": retention}).encode("utf-8")])
            for table in manifest["tables"]:
                write_file("data/" + table + ".json", json_array(table))
            for table, fields in {"inventory": ("id", "url", "title", "type", "first_seen", "last_seen"), "contents": ("id", "title", "type", "status", "published_url", "scheduled_at", "published_at"), "runs": ("id", "kind", "status", "created_at", "finished_at", "error")}.items():
                if table not in manifest["tables"]:
                    continue
                def csv_rows(table=table, fields=fields):
                    yield b"\xef\xbb\xbf" + _csv_row(fields)
                    for row in records(table):
                        data = row.get("data") if isinstance(row.get("data"), dict) else {}
                        yield _csv_row([row.get(field, data.get(field, "")) for field in fields])
                write_file("csv/" + table + ".csv", csv_rows())
            for row in records("contents"):
                data = row.get("data") if isinstance(row.get("data"), dict) else {}
                name, html = _safe_id(row["id"]), str(data.get("html", ""))
                write_file("contents/" + name + ".html", [html.encode("utf-8")])
                sources = data.get("sources", []) if isinstance(data.get("sources"), list) else []
                markdown = "# " + str(data.get("title", row["id"])) + "\n\n" + BeautifulSoup(html, "html.parser").get_text("\n", strip=True) + "\n\nKaynaklar\n" + "\n".join("- " + (str(item.get("url", "")) if isinstance(item, dict) else str(item)) for item in sources)
                write_file("contents/" + name + ".md", [markdown.encode("utf-8")])
            readme = "# Proje veri dışa aktarımı\n\nProje: " + site_id + "\nAnlık görüntü: " + manifest["snapshotAt"] + "\n\nJSON kayıtları data/, okunabilir içerikler contents/, listeler csv/ altındadır. SHA256 değerleri manifest.json dosyasında her dışa aktarılan dosyayı doğrular. Sıkıştırılan eski çalışma ayrıntıları JSON geçmişine geri açılmıştır; kimlik bilgileri çıkarılmıştır. API anahtarları ve bağlantı şifreleri bu paketle geri yüklenmez.\n\n" + "\n\n".join(LIMITATIONS)
            write_file("README.md", [readme.encode("utf-8")])
            manifest.update(snapshotBytes=snapshot_bytes, uncompressedBytes=written, finishedAt=now(), checksumScope="all listed files except manifest.json")
            manifest_bytes = dump(manifest).encode("utf-8")
            if written + len(manifest_bytes) > EXPORT_MAX_BYTES or time.monotonic() > deadline:
                raise ExportLimitError("Dışa aktarım manifestiyle birlikte boyut veya süre sınırını aşıyor.")
            archive.writestr("manifest.json", manifest_bytes)
        for file in directory.glob("*.jsonl"):
            file.unlink()
        return bundle
    except Exception:
        bundle.cleanup()
        raise
