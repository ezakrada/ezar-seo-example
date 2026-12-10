"""Bounded, tenant-scoped evidence sent to editorial models.

The durable inventory remains complete. These helpers choose a balanced working
set instead of repeating an entire catalogue in every model request.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit


PROMPT_MAX_BYTES = 70_000
CATALOG_TEXT_MAX_AGE = timedelta(hours=48)


def catalog_description(page):
    """Return only a current, identity-bound successful catalogue observation.

    An empty response means unknown description, not proof of absent features.
    Public page observations remain a separate source and never refresh this age.
    """
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    proof = meta.get("authenticatedCatalogText")
    if not isinstance(proof,dict) or proof.get("current") is not True or proof.get("url")!=page.get("url") or page.get("active") is False:
        return ""
    identifier = next((str(meta[key])[:200] for key in ("ikasProductId","catalogRecordId","wordpressId") if isinstance(meta.get(key),(str,int)) and not isinstance(meta.get(key),bool)),"")
    if proof.get("recordId","")!=identifier:
        return ""
    try:
        stamp = datetime.fromisoformat(str(proof.get("observedAt","")))
        age = datetime.now(timezone.utc)-stamp
        if age<timedelta(minutes=-5) or age>CATALOG_TEXT_MAX_AGE:
            return ""
    except (ValueError,TypeError):
        return ""
    return proof.get("text","") if isinstance(proof.get("text"),str) else ""


def primary_evidence(page):
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    proof = meta.get("authenticatedCatalogText")
    if isinstance(proof,dict) and catalog_description(page):
        return {"source":str(proof.get("source",""))[:80],"url":page["url"],"recordId":str(proof.get("recordId",""))[:200],"observedAt":str(proof.get("observedAt",""))[:60],"descriptionStatus":"available"}
    if meta.get("hydrationSource")=="ikas_page_data" and meta.get("primaryDescriptionUrl")==page.get("url") and isinstance(meta.get("primaryProductDescription"),str) and (not meta.get("ikasProductId") or meta.get("ikasProductId")==meta.get("primaryProductId")):
        return {"source":"ikas_page_data","url":page["url"],"recordId":str(meta.get("primaryProductId","") or "")[:200],"descriptionStatus":"available" if meta["primaryProductDescription"].strip() else "unknown"}
    if isinstance(proof,dict):
        return {"source":str(proof.get("source",""))[:80],"url":page["url"],"descriptionStatus":"unknown"}
    return None


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def size(value):
    return len(encoded(value).encode("utf-8"))


def clip(value, budget):
    """Keep an actual UTF-8 prefix; never invent, rewrite or cut a URL."""
    return str(value or "").encode("utf-8")[:max(0, budget)].decode("utf-8", errors="ignore")


def same_site(base, target):
    try:
        left, right = urlsplit(base), urlsplit(target)
        return right.scheme in ("http", "https") and not right.username and not right.password and (
            left.scheme, left.hostname, left.port or (443 if left.scheme == "https" else 80)
        ) == (right.scheme, right.hostname, right.port or (443 if right.scheme == "https" else 80))
    except (ValueError, TypeError, AttributeError):
        return False


def _language(value):
    if isinstance(value,dict):
        value = value.get("text") or value.get("value") or value.get("name")
    if isinstance(value,str) and re.fullmatch(r"[a-zA-Z]{2,3}(?:[-_][a-zA-Z0-9]{2,8})*",value.strip()):
        return value.strip().replace("_","-").casefold().split("-")[0]
    return ""


def primary_language(site, pages):
    """Prefer the observed canonical entry page over an inferred profile language."""
    entry = urlsplit(site["url"])
    for page in pages:
        if not isinstance(page,dict) or not same_site(site["url"],page.get("url","")):
            continue
        target = urlsplit(page["url"])
        if target.path.rstrip("/")==entry.path.rstrip("/") and target.query==entry.query:
            meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
            if language := _language(meta.get("language")):
                return language
    profile = site.get("profile") if isinstance(site.get("profile"),dict) else {}
    return _language(profile.get("language")) or _language(site.get("language"))


def editorial_priority(site, page, language=""):
    """Language/canonical identity outrank rotation; trust only current API proof."""
    meta = page.get("meta") if isinstance(page.get("meta"),dict) else {}
    observed_language = _language(meta.get("language"))
    # A two-letter locale prefix is useful when an API omits HTML metadata;
    # ordinary long product/service slugs are never interpreted as languages.
    prefix = urlsplit(page["url"]).path.strip("/").split("/",1)[0]
    path_language = _language(prefix) if re.fullmatch(r"[a-zA-Z]{2}(?:[-_][a-zA-Z0-9]{2,8})*",prefix) else ""
    actual_language = observed_language or path_language
    authoritative = bool(catalog_description(page))
    language_rank = 0 if not language or actual_language==language else 2 if actual_language else 0 if authoritative else 1
    canonical = meta.get("canonical")
    alias = bool(isinstance(canonical,str) and canonical and canonical.rstrip("/")!=page["url"].rstrip("/"))
    return language_rank, int(alias), 0 if authoritative else 1


def focused_offerings(site, pages):
    """Do not rotate into translated duplicates while a primary catalogue exists."""
    language = primary_language(site,pages)
    candidates = [page for page in pages if page.get("type") in ("product","service") and isinstance(page.get("title"),str) and page["title"].strip() and isinstance(page.get("text"),str) and page["text"].strip()]
    if not candidates:
        return []
    best = min(editorial_priority(site,page,language) for page in candidates)
    return [page for page in candidates if editorial_priority(site,page,language)==best]


def ordered_pages(site, pages):
    """Reserve business context, then prefer genuinely new/changed offerings."""
    own, seen = [], set()
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("url"), str):
            continue
        url = page["url"]
        if url in seen or len(url.encode("utf-8")) > 2500 or not same_site(site["url"], url):
            continue
        if page.get("active") is False or page.get("status") in ("deleted", "inactive", "unpublished", "retired"):
            continue
        meta = page.get("meta") if isinstance(page.get("meta"), dict) else {}
        if page.get("type") in ("probe", "ikas_probe") or re.search(r"\bnoindex\b", str(meta.get("robots", "")), re.I):
            continue
        status = meta.get("status")
        if isinstance(status, int) and (status < 200 or status >= 400):
            continue
        seen.add(url)
        own.append(page)

    def business(page):
        path = urlsplit(page["url"]).path.strip("/").casefold()
        if not path:
            return 0
        if re.search(r"(?:^|/)(?:hakk[iı]m[iı]zda|about(?:-us)?|kurumsal|hizmetler(?:imiz)?|services?)(?:/|$|[.-])", path):
            return 1
        return 2

    def freshness(page):
        return (str(page.get("lastChangedAt") or page.get("firstSeen", "")), str(page.get("firstSeen", "")), str(page.get("lastSeen", "")))

    language = primary_language(site,own)
    priority = lambda page: editorial_priority(site,page,language)
    base = sorted((p for p in own if business(p) < 2 and p.get("type") not in ("product","service") and priority(p)[0]<2 and not priority(p)[1]), key=lambda p: (business(p), priority(p), p["url"]))[:3]
    changed = sorted((p for p in own if p.get("change") in ("new", "changed")), key=freshness, reverse=True)
    changed.sort(key=lambda p: (priority(p), p.get("change") != "new", p.get("type") not in ("product", "service")))
    offerings = sorted((p for p in own if p.get("type") in ("product", "service")),key=priority)
    result, used = [], set()
    # Do not let a large changed catalogue remove all corporate context; do not
    # let a large static sitemap hide a newly added product either.
    working = changed + offerings + own
    # Sort the full tail, not only each group: a new translated page must not
    # precede an unchanged, current canonical native service.
    working.sort(key=priority)
    for page in base + working:
        if page["url"] not in used:
            used.add(page["url"])
            result.append(page)
    return result


def bounded_records(rows, *, budget, text_key="text", text_bytes=2800, limit=20):
    """Bound serialized rows, retaining exact URL identities and text prefixes."""
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("url"), str):
            continue
        if len(row["url"].encode("utf-8")) > 2500:
            continue
        item = {"url": row["url"], "title": clip(row.get("title"), 450)}
        for key in ("type", "source", "change", "verification"):
            if isinstance(row.get(key), str):
                item[key] = clip(row[key], 80)
        if isinstance(row.get("image"), str) and len(row["image"].encode("utf-8")) <= 2500:
            item["image"] = row["image"]
        provenance = row.get("primaryEvidence")
        if isinstance(provenance,dict) and provenance.get("url")==row["url"]:
            item["primaryEvidence"] = {key:clip(provenance[key],200 if key=="recordId" else 80) for key in ("source","recordId","observedAt","descriptionStatus") if isinstance(provenance.get(key),str)}
            item["primaryEvidence"]["url"] = row["url"]
        item[text_key] = clip(row.get(text_key), text_bytes)
        item["evidenceTruncated"] = bool(row.get("evidenceTruncated") or item[text_key]!=str(row.get(text_key) or ""))
        if size(result + [item]) > budget:
            # Escaped quotes and multibyte letters count toward the budget too.
            remaining = budget - size(result + [{**item, text_key: ""}])
            item[text_key] = clip(item[text_key], remaining)
            while item[text_key] and size(result + [item]) > budget:
                item[text_key] = clip(item[text_key], len(item[text_key].encode("utf-8")) // 2)
            item["evidenceTruncated"] = True
        if size(result + [item]) <= budget and (text_bytes == 0 or item[text_key].strip()):
            result.append(item)
        if len(result) >= limit:
            break
    return result


def pages(site, inventory, *, budget=30_000, limit=18, corpus=None):
    rows = []
    for page in ordered_pages(site, inventory):
        rows.append({**page, "text": corpus(page) if corpus else page.get("text", ""),"primaryEvidence":primary_evidence(page)})
    return bounded_records(rows, budget=budget, limit=limit)


def profile(profile, allowed_urls, *, budget=6000):
    """Pass small source-backed profile facts, never its unbounded audit trail."""
    if not isinstance(profile, dict):
        return {}
    result = {key: clip(profile.get(key), 1000 if key == "summary" else 250)
              for key in ("name", "summary", "industry", "language")
              if isinstance(profile.get(key), str)}
    for field in ("products", "services", "audience"):
        result[field] = []
        for fact in profile.get(field, []) if isinstance(profile.get(field), list) else []:
            if not isinstance(fact, dict) or fact.get("evidenceUrl") not in allowed_urls:
                continue
            value = fact.get("name") or fact.get("text")
            if not isinstance(value, str):
                continue
            item = {"name" if field != "audience" else "text": clip(value, 300), "evidenceUrl": fact["evidenceUrl"]}
            result[field].append(item)
            if size(result) > budget:
                result[field].pop()
                break
            if len(result[field]) >= 12:
                break
    return result


def research_notes(analysis, source_map, *, budget=2500):
    """Retain only observations whose quote still fits the shown source text."""
    if not isinstance(analysis, dict):
        return {}
    result = {}
    for field in ("observations", "topics", "competitors"):
        result[field] = []
        for fact in analysis.get(field, []) if isinstance(analysis.get(field), list) else []:
            if not isinstance(fact, dict) or fact.get("evidenceUrl") not in source_map:
                continue
            text, quote = fact.get("text") or fact.get("observation"), fact.get("excerpt")
            if not isinstance(text, str) or not isinstance(quote, str) or quote not in source_map[fact["evidenceUrl"]]["text"]:
                continue
            item = {"text": clip(text, 400), "excerpt": clip(quote, 600), "evidenceUrl": fact["evidenceUrl"]}
            result[field].append(item)
            if size(result) > budget:
                result[field].pop()
                break
            if len(result[field]) >= 3:
                break
    return result


def messages(system, knowledge):
    result = [{"role": "system", "content": system}, {"role": "user", "content": encoded(knowledge)}]
    # Quotes/backslashes inside source text are escaped a second time by the
    # outer provider request. Account for that actual serialized request size.
    records = list(knowledge.get("pages", [])) + list(knowledge.get("sources", []))
    if isinstance(knowledge.get("research"), dict):
        records += list(knowledge["research"].get("sources", []))
    while size(result) > PROMPT_MAX_BYTES:
        candidates = [(len(row.get(key, "").encode("utf-8")), row, key)
                      for row in records if isinstance(row, dict)
                      for key in ("text", "corpus") if isinstance(row.get(key), str) and len(row[key].encode("utf-8")) > 256]
        if not candidates:
            break
        length, row, key = max(candidates, key=lambda candidate: candidate[0])
        row[key] = clip(row[key], length // 2)
        result[1]["content"] = encoded(knowledge)
    if size(result) > PROMPT_MAX_BYTES:
        raise ValueError("AI kaynak paketi boyut sınırını aştı; içerik üretilmedi.")
    return result
