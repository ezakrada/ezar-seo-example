"""Durable, site-scoped storage. Never put plaintext credentials in JSON payloads."""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

DATA_DIR = Path(os.environ.get("SEO_DATA_DIR", "./data")).resolve()


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@contextmanager
def db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DATA_DIR / "seo.db", timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db():
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY,password_hash TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(token_hash TEXT PRIMARY KEY,username TEXT NOT NULL,expires REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS login_attempts(address TEXT NOT NULL,attempted REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_attempts ON login_attempts(address,attempted);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sites(id TEXT PRIMARY KEY,data TEXT NOT NULL,secrets TEXT NOT NULL DEFAULT '{}',created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS inventory(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,data TEXT NOT NULL,hash TEXT NOT NULL,first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,UNIQUE(site_id,url));
        CREATE TABLE IF NOT EXISTS inventory_tracking(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,started_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS inventory_source_states(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,url TEXT NOT NULL,source TEXT NOT NULL,signature TEXT NOT NULL,first_seen TEXT NOT NULL,last_seen TEXT NOT NULL,PRIMARY KEY(site_id,url,source));
        CREATE TABLE IF NOT EXISTS inventory_events(id INTEGER PRIMARY KEY AUTOINCREMENT,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,inventory_id TEXT NOT NULL REFERENCES inventory(id) ON DELETE CASCADE,url TEXT NOT NULL,event TEXT NOT NULL,source TEXT NOT NULL,data TEXT NOT NULL,detected_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_inventory_events_site ON inventory_events(site_id,detected_at DESC,id DESC);
        CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,kind TEXT NOT NULL,status TEXT NOT NULL,steps TEXT NOT NULL DEFAULT '[]',result TEXT NOT NULL DEFAULT '{}',error TEXT,created_at TEXT NOT NULL,started_at TEXT,finished_at TEXT);
        CREATE TABLE IF NOT EXISTS contents(id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,status TEXT NOT NULL,type TEXT NOT NULL,data TEXT NOT NULL,body_hash TEXT NOT NULL,scheduled_at TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,published_at TEXT,published_url TEXT,publish_attempts INTEGER NOT NULL DEFAULT 0,last_error TEXT,approved_at TEXT);
        CREATE INDEX IF NOT EXISTS idx_contents_site ON contents(site_id,status);
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,site_id TEXT REFERENCES sites(id) ON DELETE CASCADE,kind TEXT NOT NULL,ref_id TEXT NOT NULL,status TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,due_at REAL NOT NULL,last_error TEXT,created_at TEXT NOT NULL,UNIQUE(kind,ref_id));
        CREATE INDEX IF NOT EXISTS idx_jobs_due ON jobs(status,due_at);
        CREATE TABLE IF NOT EXISTS activities(id INTEGER PRIMARY KEY AUTOINCREMENT,site_id TEXT REFERENCES sites(id) ON DELETE CASCADE,title TEXT NOT NULL,detail TEXT NOT NULL,kind TEXT NOT NULL,created_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS schedules(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,last_date TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ikas_publications(site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,publication_key TEXT NOT NULL,payload_hash TEXT NOT NULL,data TEXT NOT NULL DEFAULT '{}',status TEXT NOT NULL,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,PRIMARY KEY(site_id,publication_key));
        """)
        # Start history at adoption of this schema, never backdate observations
        # or invent historical product events for the existing catalogue.
        con.execute("INSERT INTO inventory_tracking(site_id,started_at) SELECT id,? FROM sites WHERE id NOT IN (SELECT site_id FROM inventory_tracking)", (now(),))


def site_record(row, include_secrets=False):
    if not row:
        return None
    result = json.loads(row["data"])
    result.update(id=row["id"], createdAt=row["created_at"])
    result.setdefault("ikasAuthMode","oauth")
    stored = json.loads(row["secrets"])
    result["ikasCredentialsConfigured"] = {"clientId":bool(stored.get("ikasClientId")),"clientSecret":bool(stored.get("ikasClientSecret")),"mcpToken":bool(stored.get("ikasMcpToken"))}
    if include_secrets:
        result["_secrets"] = stored
    return result


def activity(site_id, title, detail="", kind="info"):
    with db() as con:
        con.execute("INSERT INTO activities(site_id,title,detail,kind,created_at) VALUES(?,?,?,?,?)", (site_id,title,detail,kind,now()))
