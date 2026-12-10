"""Reviewed body corrections to known ikas FILEs; never creates remote records.

prepare() reads and journals the exact source. reconcile() submits at most one
UPDATE per known FILE per pass and returns pending while native/CDN reads converge.
There is no automatic scheduler, public route or rollback of editorial changes.
"""
import hashlib
import json
import re

from bs4 import BeautifulSoup

from . import engine, ikas, technical_seo as technical
from .db import db, dump, now
from .ikas_render import render_article, render_hub
from .network import NetworkError, request

MAX_HTML = 800_000
MAX_WRITES = 3
ACTIVE = ("prepared", "submitting", "pending", "content_verified", "hub_pending")


def init_schema():
    technical.init_schema()
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS editorial_corrections(
          id TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
          content_id TEXT NOT NULL REFERENCES contents(id) ON DELETE CASCADE,request_key TEXT NOT NULL,
          status TEXT NOT NULL,data TEXT NOT NULL,before_data TEXT NOT NULL,after_data TEXT NOT NULL,
          created_at TEXT NOT NULL,updated_at TEXT NOT NULL,UNIQUE(site_id,content_id,request_key));
        CREATE UNIQUE INDEX IF NOT EXISTS editorial_correction_active ON editorial_corrections(content_id)
          WHERE status IN ('prepared','submitting','pending','content_verified','hub_pending');
        """)


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _html(value):
    return technical._html(value)


def _load(site_id, identifier):
    with db() as con:
        row = con.execute("SELECT * FROM editorial_corrections WHERE site_id=? AND id=?", (site_id, identifier)).fetchone()
    if not row:
        raise ValueError("Düzeltme bu projeye ait değil.")
    return {**dict(row), **{key: json.loads(row[key]) for key in ("data", "before_data", "after_data")}}


def _summary(row):
    return {"correctionId": row["id"], "siteId": row["site_id"], "contentId": row["content_id"], "status": row["status"], "url": row["data"]["target"]["url"], "scriptId": row["data"]["target"]["id"], "writeAttempts": row["data"].get("writeAttempts", 0), "nativeHash": _hash(row["after_data"]["nativeHtml"]), "hub": row["data"].get("hub", {}).get("state", "not_started")}


def find(site_id, content_id, request_key):
    init_schema()
    with db() as con:
        row = con.execute("SELECT id FROM editorial_corrections WHERE site_id=? AND content_id=? AND request_key=?", (site_id, content_id, request_key)).fetchone()
    return _summary(_load(site_id, row["id"])) if row else None


def _save(row, status):
    with db() as con:
        con.execute("UPDATE editorial_corrections SET status=?,data=?,updated_at=? WHERE id=? AND site_id=?", (status, dump(row["data"]), now(), row["id"], row["site_id"]))
    row["status"] = status
    return _summary(row)


def _records(con, site_id, content_id):
    content = con.execute("SELECT * FROM contents WHERE id=? AND site_id=?", (content_id, site_id)).fetchone()
    ledger = con.execute("SELECT * FROM ikas_publications WHERE site_id=? AND publication_key=?", (site_id, content_id)).fetchone()
    if not content or not ledger:
        raise ValueError("Yayınlanmış içerik ve mevcut FILE kaydı birlikte bulunmalıdır.")
    return dict(content), dict(ledger)


def _idle(con, site_id, content_id):
    if con.execute("SELECT 1 FROM jobs WHERE site_id=? AND status='running' AND (kind='technical' OR (kind='publish' AND ref_id=?))", (site_id, content_id)).fetchone():
        raise ValueError("Bu yayın için çalışan işlem varken düzeltme yapılamaz.")


def _current(row):
    site = engine.get_site(row["site_id"], True)
    if not ikas.file_ready(site) or ikas._configuration_snapshot(site) != row["data"]["configuration"]:
        raise ValueError("Düzeltmenin mağaza bağlantısı değişti.")
    with db() as con:
        _idle(con, row["site_id"], row["content_id"])
    return site


def _guard(row, *, after=False):
    _current(row)
    expected = row["after_data"] if after else row["before_data"]
    with db() as con:
        actual = _records(con, row["site_id"], row["content_id"])
    if actual[0] != expected["content"] or actual[1] != expected["ledger"]:
        raise ValueError("İçerik veya yayın defteri düzeltme sırasında değişti.")


def _public(site, target, expected):
    result = request(target["url"], timeout=20, max_bytes=MAX_HTML + 200_000)
    headers = result["headers"]
    if result["status"] != 200 or result["url"] != target["url"] or "text/html" not in headers.get("content-type", "").lower() or "attachment" in headers.get("content-disposition", "").lower():
        raise NetworkError("Düzeltilen URL henüz gerçek HTML sunmuyor.")
    value = _html(result["body"].decode("utf-8-sig", errors="strict"))
    soup = BeautifulSoup(value, "html.parser")
    canonical = soup.find_all("link", rel="canonical")
    marker = soup.find("meta", attrs={"name": "ezar-seo-content-id"})
    robots = headers.get("x-robots-tag", "") + " " + " ".join(str(tag.get("content", "")) for tag in soup.find_all("meta") if str(tag.get("name", "")).lower() in ("robots", "googlebot", "bingbot"))
    if len(canonical) != 1 or canonical[0].get("href") != target["url"] or not marker or marker.get("content") != target["contentId"] or re.search(r"\b(?:noindex|none)\b", robots, re.I):
        raise ValueError("Canlı sayfanın kimliği veya indekslenebilirliği değişti.")
    if _hash(value) != _hash(_html(expected)):
        raise NetworkError("Tam canlı HTML henüz düzeltilen sürümle eşleşmiyor.")
    return value


def prepare(site_id, content_id, patch, *, reason, request_key):
    """Persist a reviewed body-only intent; this function performs no UPDATE API call."""
    init_schema()
    if not isinstance(patch, dict) or set(patch) != {"html"} or not isinstance(patch["html"], str) or len(patch["html"].encode()) > MAX_HTML:
        raise ValueError("Düzeltme yalnız sınırlı HTML gövdesini değiştirebilir.")
    if not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 1000 or not isinstance(request_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", request_key):
        raise ValueError("İncelenmiş düzeltme nedeni ve sabit istek kimliği gerekir.")
    existing = find(site_id, content_id, request_key)
    if existing:
        row = _load(site_id, existing["correctionId"])
        if row["data"]["patchHash"] != _hash(dump(patch)):
            raise ValueError("Düzeltme istek kimliği farklı metinle kullanılamaz.")
        return existing
    with technical._lease(site_id):
        site = engine.get_site(site_id, True)
        if not ikas.file_ready(site):
            raise ValueError("Düzeltme için güncel FILE doğrulaması gerekir.")
        with db() as con:
            _idle(con, site_id, content_id)
            content, ledger = _records(con, site_id, content_id)
        original, publication = json.loads(content["data"]), json.loads(ledger["data"])
        if content["status"] != "published" or ledger["status"] != "verified" or publication.get("kind") != "content" or not publication.get("verified") or publication.get("fingerprint") != ikas._fingerprint(site) or not publication.get("scriptId") or content["published_url"] != publication.get("url"):
            raise ValueError("Düzeltme yalnız aynı mağazadaki doğrulanmış mevcut yayına uygulanır.")
        if publication.get("item", {}).get("html") != original.get("html") or publication["item"].get("title") != original.get("title") or ledger["payload_hash"] != _hash(dump(publication["item"])):
            raise ValueError("İçerik gövdesi ve sabit yayın isteği aynı sürüme ait değil.")
        target = {"adapter": "ikas_file", "key": content_id, "id": publication["scriptId"], "fileName": publication["fileName"], "contentId": publication["contentId"], "url": publication["url"]}
        native = technical._read(site, target)
        _public(site, target, native["values"]["html"])
        clean, body_hash = engine.quality_gate(site_id, {**original, **patch}, current_id=content_id, for_publish=True)
        if clean["html"] == original.get("html"):
            raise ValueError("İçerik gövdesinde düzeltme bulunmuyor.")
        before_document = BeautifulSoup(native["values"]["html"], "html.parser")
        old_render = BeautifulSoup(render_article(site, publication["item"], publication["contentId"], publication["url"], site["url"].rstrip("/") + "/" + ikas.HUB_FILE), "html.parser")
        new_item = {**publication["item"], "html": clean["html"]}
        new_render = BeautifulSoup(render_article(site, new_item, publication["contentId"], publication["url"], site["url"].rstrip("/") + "/" + ikas.HUB_FILE), "html.parser")
        prose = before_document.select("article.article > div.prose")
        if len(prose) != 1 or str(prose[0]) != str(old_render.select_one("article.article > div.prose")) or not before_document.h1 or before_document.h1.get_text(" ", strip=True) != original["title"]:
            raise ValueError("Mevcut canlı makale gövdesi yayın defteriyle eşleşmiyor.")
        headings = lambda document: [tag.get_text(" ", strip=True) for tag in document.select(".prose h2,.prose h3,.prose h4")]
        if headings(old_render) != headings(new_render):
            raise ValueError("Bu düzeltme yolu başlık veya içindekiler yapısını değiştiremez.")
        prose[0].replace_with(new_render.select_one("article.article > div.prose"))
        desired = _html(str(before_document))
        if len(desired.encode()) > MAX_HTML:
            raise ValueError("Düzeltilen belge güvenli boyut sınırını aşıyor.")
        after_content = {**content, "data": dump({**original, "html": clean["html"], "wordCount": clean["wordCount"]}), "body_hash": body_hash}
        after_ledger = {**ledger, "payload_hash": _hash(dump(new_item)), "data": dump({**publication, "item": new_item})}
        identifier, stamp = engine.ident(), now()
        record = {"id": identifier, "site_id": site_id, "content_id": content_id, "status": "prepared", "data": {"reason": reason.strip(), "patchHash": _hash(dump(patch)), "configuration": ikas._configuration_snapshot(site), "target": target, "sourceVersion": native.get("version"), "writeAttempts": 0}, "before_data": {"content": content, "ledger": ledger, "nativeHtml": native["values"]["html"]}, "after_data": {"content": after_content, "ledger": after_ledger, "nativeHtml": desired}}
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            _idle(con, site_id, content_id)
            actual = _records(con, site_id, content_id)
            if actual != (content, ledger):
                raise ValueError("Kaynak düzeltme hazırlanırken değişti.")
            ikas._assert_current(site)
            con.execute("INSERT INTO editorial_corrections VALUES(?,?,?,?,?,?,?,?,?,?)", (identifier, site_id, content_id, request_key, "prepared", dump(record["data"]), dump(record["before_data"]), dump(record["after_data"]), stamp, stamp))
        return _summary(record)


def _commit_article(row):
    site = _current(row)
    before, after = row["before_data"], row["after_data"]
    stamp = now()
    after["content"]["updated_at"] = stamp
    publication = json.loads(after["ledger"]["data"])
    publication.update(editorialCorrectionId=row["id"], editorialHtmlHash=_hash(after["nativeHtml"]), editorialVerifiedAt=stamp, verifiedAt=stamp)
    after["ledger"].update(data=dump(publication), updated_at=stamp)
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        _idle(con, row["site_id"], row["content_id"])
        if _records(con, row["site_id"], row["content_id"]) != (before["content"], before["ledger"]):
            raise ValueError("Yerel yayın kaydı değişti; düzeltme üzerine yazmadı.")
        ikas._assert_current(site)
        con.execute("UPDATE contents SET data=?,body_hash=?,updated_at=? WHERE id=? AND site_id=?", (after["content"]["data"], after["content"]["body_hash"], stamp, row["content_id"], row["site_id"]))
        con.execute("UPDATE ikas_publications SET data=?,payload_hash=?,updated_at=? WHERE site_id=? AND publication_key=?", (after["ledger"]["data"], after["ledger"]["payload_hash"], stamp, row["site_id"], row["content_id"]))
        row["data"]["articleCommitted"] = True
        con.execute("UPDATE editorial_corrections SET status='content_verified',data=?,after_data=?,updated_at=? WHERE id=? AND site_id=?", (dump(row["data"]), dump(after), stamp, row["id"], row["site_id"]))
        con.execute("INSERT INTO activities(site_id,title,detail,kind,created_at) VALUES(?,?,?,?,?)", (row["site_id"], "Yayımlanmış içerik düzeltildi", row["data"]["target"]["url"] + " · " + row["id"], "success", stamp))
    row["status"] = "content_verified"


def _hub(row, site):
    key = "hub:" + ikas._fingerprint(site)
    old = ikas._row(site["id"], key)
    if not old or not old["data"].get("scriptId") or old["data"].get("kind") != "hub" or old["data"].get("fingerprint") != ikas._fingerprint(site):
        row["data"]["hub"] = {"state": "missing_known_file"}
        return _save(row, "hub_pending")
    if old["status"] == "updating" and old["data"].get("lease") != "editorial:" + row["id"]:
        raise NetworkError("İçerik merkezi başka bir işlemde güncelleniyor.")
    target = {"adapter": "ikas_file", "key": key, "id": old["data"]["scriptId"], "fileName": old["data"]["fileName"], "contentId": "ezar-seo-hub-index", "url": old["data"]["url"]}
    progress = row["data"].get("hub")
    if not progress or "desiredHtml" not in progress:
        native = technical._read(site, target)
        _public(site, target, native["values"]["html"])
        articles = ikas._verified_articles(site)
        items = [{**article["item"], "url": article["url"], "siteId": site["id"], "verified": True, "status": "published"} for article in articles]
        external = ikas._external_hub_items(site, old["data"], {item["url"] for item in items})
        progress = {"state": "prepared", "target": target, "beforeHtml": native["values"]["html"], "beforeData": old["data"], "beforeUpdatedAt": old["updated_at"], "desiredHtml": render_hub(site, items + external, target["url"]), "externalItems": external, "writeAttempts": 0}
        row["data"]["hub"] = progress
        _save(row, "hub_pending")
    if progress["target"] != target or old["updated_at"] != progress["beforeUpdatedAt"] or old["data"] != progress["beforeData"]:
        raise ValueError("İçerik merkezi başka bir işlemde değişti; üzerine yazılmadı.")
    native = technical._read(site, target)
    current, desired = native["values"]["html"], _html(progress["desiredHtml"])
    if current != desired:
        if current != _html(progress["beforeHtml"]):
            raise ValueError("İçerik merkezi kaynak sürümü değişti.")
        if progress.get("writeAccepted") or progress["writeAttempts"] >= MAX_WRITES:
            return _save(row, "hub_pending")
        _public(site, target, progress["beforeHtml"])
        if not progress.get("claimed"):
            with db() as con:
                con.execute("BEGIN IMMEDIATE")
                current_row = con.execute("SELECT * FROM ikas_publications WHERE site_id=? AND publication_key=?", (site["id"], key)).fetchone()
                if not current_row or current_row["updated_at"] != progress["beforeUpdatedAt"] or json.loads(current_row["data"]) != progress["beforeData"]:
                    raise ValueError("İçerik merkezi yazma öncesinde değişti.")
                progress["originalLedger"] = dict(current_row)
                progress["beforeData"] = {**progress["beforeData"], "lease": "editorial:" + row["id"]}
                progress["beforeUpdatedAt"], progress["claimed"] = now(), True
                con.execute("UPDATE ikas_publications SET status='updating',data=?,updated_at=? WHERE site_id=? AND publication_key=?", (dump(progress["beforeData"]), progress["beforeUpdatedAt"], site["id"], key))
                con.execute("UPDATE editorial_corrections SET data=?,updated_at=? WHERE id=? AND site_id=?", (dump(row["data"]), now(), row["id"], row["site_id"]))
        progress["writeAttempts"] += 1
        _save(row, "hub_pending")
        technical._write(site, target, {"html": desired}, ["html"])
        progress["writeAccepted"] = True
        _save(row, "hub_pending")
    if technical._read(site, target)["values"]["html"] != desired:
        return _save(row, "hub_pending")
    _public(site, target, desired)
    ikas._assert_current(site)
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        current_row = con.execute("SELECT data,updated_at FROM ikas_publications WHERE site_id=? AND publication_key=?", (site["id"], key)).fetchone()
        if not current_row or current_row["updated_at"] != progress["beforeUpdatedAt"] or json.loads(current_row["data"]) != progress["beforeData"]:
            raise ValueError("İçerik merkezi doğrulama sırasında değişti.")
        data = {**progress["beforeData"], "externalItems": progress["externalItems"], "submittedHtmlHash": _hash(desired), "verified": True, "verifiedAt": now(), "editorialCorrectionId": row["id"]}
        con.execute("UPDATE ikas_publications SET data=?,status='verified',updated_at=? WHERE site_id=? AND publication_key=?", (dump(data), now(), site["id"], key))
    progress["state"] = "verified"
    return _save(row, "completed")


def reconcile(site_id, correction_id):
    """Bounded reconciliation; CDN lag is a durable pending state, never success."""
    init_schema()
    row = _load(site_id, correction_id)
    if row["status"] in ("completed", "conflict"):
        return _summary(row)
    with technical._lease(site_id):
        try:
            site = _current(row)
            committed = row["data"].get("articleCommitted", False)
            _guard(row, after=committed)
            if not committed:
                target = row["data"]["target"]
                native = technical._read(site, target)
                current, desired = native["values"]["html"], row["after_data"]["nativeHtml"]
                if current != desired:
                    if current != row["before_data"]["nativeHtml"] or native.get("version") != row["data"]["sourceVersion"]:
                        raise ValueError("Düzeltme kaynak dosyasının sürümü değişti.")
                    if row["data"].get("writeAccepted") or row["data"]["writeAttempts"] >= MAX_WRITES:
                        return _save(row, "pending")
                    _public(site, target, current)
                    _guard(row)
                    row["data"]["writeAttempts"] += 1
                    _save(row, "submitting")
                    technical._write(site, target, {"html": desired}, ["html"])
                    row["data"]["writeAccepted"] = True
                    _save(row, "pending")
                if technical._read(site, target)["values"]["html"] != desired:
                    return _save(row, "pending")
                _public(site, target, desired)
                _guard(row)
                _commit_article(row)
            item = json.loads(row["after_data"]["content"]["data"])
            engine.put_inventory(site_id, {"url": row["data"]["target"]["url"], "title": item["title"], "text": engine.content_text(item["html"]), "type": item["type"], "source": "published", "meta": {"description": item.get("metaDescription", "")}, "image": item.get("coverImage", "")})
            return _hub(row, site)
        except NetworkError:
            return _save(row, "hub_pending" if row["data"].get("articleCommitted") else "pending")
        except ValueError:
            _save(row, "conflict")
            raise
