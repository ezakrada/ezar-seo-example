"""Bounded public crawling helpers and evidence-checked optional extraction.

Provider APIs: https://docs.firecrawl.dev/api-reference/endpoint/scrape
https://docs.tavily.com/documentation/api-reference/endpoint/extract
"""
from html import escape
import re
import json
import unicodedata
import xml.etree.ElementTree as ET
from urllib.parse import parse_qsl, urlsplit, urljoin, quote

from bs4 import BeautifulSoup

from .network import NetworkError

HTML_MAX_BYTES = 5 * 1024 * 1024
SITEMAP_MAX_BYTES = 2 * 1024 * 1024
SITEMAP_MAX_DOCUMENTS = 8
SITEMAP_MAX_DEPTH = 3
SITEMAP_MAX_URLS = 200
IKAS_DATA_MAX_BYTES = 512 * 1024
IKAS_DESCRIPTION_MAX_BYTES = 24 * 1024


def ikas_product_data(document, url, *, product_id=None, product_name=None):
    """Read only the identity-bound main product in ikas' JSON assignment.

    Never execute JavaScript or recursively search recommendation products. A
    public observation is not evidence that the authenticated catalogue is full.
    """
    soup = document if isinstance(document, BeautifulSoup) else BeautifulSoup(document, "html.parser")
    scripts = soup.find_all("script", id="__IKAS_DATA__", limit=2)
    canonicals = soup.find_all("link", rel="canonical", limit=2)
    if len(scripts) != 1 or len(canonicals) != 1:
        return None
    canonical = canonicals[0].get("href")
    if not isinstance(canonical, str) or not canonical.strip():
        return None
    canonical = urljoin(url, canonical)
    try:
        parsed_canonical, parsed_url = urlsplit(canonical), urlsplit(url)
        if parsed_canonical.username or parsed_canonical.password or parsed_canonical.fragment or parsed_url.username or parsed_url.password:
            return None
        if _page_key(canonical) != _page_key(url):
            return None
        raw = scripts[0].string or scripts[0].get_text()
        if not isinstance(raw, str) or len(raw.encode("utf-8")) > IKAS_DATA_MAX_BYTES:
            return None
        assignment = re.match(r"\A\s*window\.__IKAS_DATA__\s*=\s*", raw)
        if not assignment:
            return None
        def unique_pairs(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("Duplicate hydration JSON key")
                value[key] = item
            return value
        def invalid_constant(value):
            raise ValueError("Non-JSON hydration constant")
        data, end = json.JSONDecoder(object_pairs_hook=unique_pairs, parse_constant=invalid_constant).raw_decode(raw, assignment.end())
        if raw[end:].strip() not in ("", ";") or not isinstance(data, dict) or data.get("pageType") != "PRODUCT":
            return None
        product = data.get("pageSpecificData")
        if not isinstance(product, dict):
            return None
        identity, name, description = product.get("id"), product.get("name"), product.get("description")
        metadata = product.get("metaData")
        slug = metadata.get("slug") if isinstance(metadata, dict) else None
        if (not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", identity)
                or not isinstance(name, str) or not name.strip() or len(name.encode("utf-8")) > 1000
                or not isinstance(description, str) or len(description.encode("utf-8")) > IKAS_DESCRIPTION_MAX_BYTES
                or not isinstance(slug, str) or not 1 <= len(slug) <= 500
                or any(char in slug for char in "/\\?#") or slug in (".", "..")
                or any(ord(char) < 33 or ord(char) == 127 for char in slug)):
            return None
        if urlsplit(url).path.rstrip("/") != "/" + quote(slug, safe="-._~"):
            return None
        if product_id is not None and identity != product_id:
            return None
        normalize = lambda value: " ".join(unicodedata.normalize("NFKC", value).casefold().split())
        if product_name is not None and (not isinstance(product_name, str) or normalize(name) != normalize(product_name)):
            return None
        return {"primaryProductDescription": visible_text(description), "primaryProductName": name.strip(),
                "primaryProductId": identity, "primaryDescriptionUrl": canonical, "hydrationSource": "ikas_page_data"}
    except (ValueError, TypeError, RecursionError, UnicodeError):
        return None


def page_priority(url):
    path = urlsplit(url).path.casefold().strip("/")
    if not path:
        return (0, 0, url)
    if re.search(r"(?:^|/)(?:hakkimizda|hakkımızda|about(?:-us)?|kurumsal|hizmetler(?:imiz)?|services?)(?:/|$|[.-])", path):
        return (1, len(path), url)
    if re.search(r"(?:^|/)(?:categories|category|categor(?:y|ies)|kategor[iı](?:ler)?|collections?|urunler|ürünler|products)(?:/|$)", path):
        # Category/index pages reveal several offerings within the page budget.
        return (2 if path.count("/") == 0 or "categor" in path or "koleksiyon" in path or "collection" in path else 3, len(path), url)
    if re.search(r"(?:^|/)(?:urun|ürün|product|shop|magaza|mağaza)(?:/|$)", path):
        return (3, len(path), url)
    return (4, len(path), url)


ROLE_NAMES = {0:"homepage",1:"about_service",2:"category",3:"product",4:"other"}
CRAWL_ROLE_TARGETS = {0:1,1:4,2:6,3:10,4:4}


def page_role(url, hints=None):
    return min(page_priority(url)[0],(hints or {}).get(url,4))


def balanced_candidates(urls, hints=None, limit=SITEMAP_MAX_URLS):
    """Retain product candidates even when categories fill an early sitemap."""
    groups = {role:[] for role in ROLE_NAMES}
    for url in sorted(set(urls),key=page_priority):
        groups[page_role(url,hints)].append(url)
    retained = []
    # Reserve most of the bounded candidate pool for individual products; page
    # selection below uses a smaller balanced budget of actual successful reads.
    for role,quota in ((0,1),(1,12),(2,40),(3,120),(4,27)):
        take = min(quota,len(groups[role]),limit-len(retained))
        retained.extend(groups[role][:take])
        del groups[role][:take]
    while len(retained)<limit and any(groups.values()):
        for role in (3,2,4,1,0):
            if groups[role] and len(retained)<limit:
                retained.append(groups[role].pop(0))
    return retained


def next_crawl_url(urls, counts, hints=None):
    """Choose success quotas, so six categories cannot starve ten products."""
    groups = {role:[] for role in ROLE_NAMES}
    for url in sorted(set(urls),key=page_priority):
        groups[page_role(url,hints)].append(url)
    for role in (0,1,2,3,4):
        if groups[role] and counts.get(role,0)<CRAWL_ROLE_TARGETS[role]:
            return groups[role][0]
    available = [role for role in (3,2,1,4,0) if groups[role]]
    role = min(available,key=lambda item:counts.get(item,0)/CRAWL_ROLE_TARGETS[item])
    return groups[role][0]


def sitemap_document(result, url):
    """Parse a bounded XML or standard newline-delimited UTF-8 text sitemap."""
    raw = result['body']
    if not isinstance(raw,bytes) or len(raw) > SITEMAP_MAX_BYTES:
        raise ValueError('Sitemap belge sınırını aşıyor.')
    mime = result.get('headers',{}).get('content-type','').split(';',1)[0].strip().lower()
    if mime == 'text/plain' and urlsplit(url).path.lower().endswith('.txt'):
        text = raw.decode('utf-8-sig')
        locations = text.splitlines()
        if not locations or len(locations) > 50000:
            raise ValueError('Metin sitemap URL sınırı geçerli değil.')
        for line in locations:
            parsed = urlsplit(line)
            if not line or len(line)>2000 or any(ord(char)<33 or ord(char)==127 for char in line) or parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
                raise ValueError('Metin sitemap yalnız geçerli mutlak URL satırları içerebilir.')
        return 'text',locations
    root = ET.fromstring(raw)
    kind = root.tag.rsplit('}',1)[-1].casefold()
    if kind not in ('sitemapindex','urlset'):
        raise ValueError('Sitemap yanıtı sitemapindex veya urlset değil.')
    return kind,[str(node.text).strip() for node in root.iter() if node.tag.rsplit('}',1)[-1]=='loc' and node.text]


def sitemap_urls(base, seeds, *, fetch, same_origin, canonical_url, frontier=None):
    """Read a bounded sitemap tree, rather than treating an index as a urlset."""
    queue = [(url, 0) for url in seeds[:3]]
    if frontier:
        frontier.admit(seeds[:3],kind='sitemap')
        queue.extend(frontier.sitemap_candidates())
    visited, urls, errors, priorities = set(), {}, [], {}
    documents = []
    def document_priority(entry):
        name = urlsplit(entry[0]).path.casefold()
        return (0 if re.search(r"page|service|about", name) else 1 if re.search(r"collection|categor", name) else 2, entry[1], name)
    while queue and len(visited) < SITEMAP_MAX_DOCUMENTS:
        queue.sort(key=lambda entry:(frontier.rank(entry[0],'sitemap'),document_priority(entry)) if frontier else document_priority(entry))
        url, depth = queue.pop(0)
        url = canonical_url(url)
        if frontier and not frontier._url(url):continue
        if url in visited or depth > SITEMAP_MAX_DEPTH or not same_origin(base, url):
            continue
        visited.add(url)
        try:
            result = fetch(url, max_bytes=SITEMAP_MAX_BYTES)
            if not same_origin(base, result["url"]) or frontier and not frontier._url(result['url']):
                raise ValueError("Sitemap farklı alan adına yönlendirildi.")
            kind,locations = sitemap_document(result,result['url'])
            locations = locations[:20000 if frontier else 2000]
            documents.append({"url": url, "kind": kind, "entries": len(locations), "depth": depth})
            if kind == "sitemapindex":
                if depth < SITEMAP_MAX_DEPTH:
                    children=[child for child in locations[:500] if same_origin(base,child) and (not frontier or frontier._url(child))]
                    if frontier:frontier.admit(children,kind='sitemap',depth=depth+1)
                    queue.extend((child, depth + 1) for child in children[:500 if frontier else 50])
            else:
                candidates = [canonical_url(child) for child in locations if same_origin(base, child) and (not frontier or frontier._url(child)) and not urlsplit(child).path.casefold().endswith((".xml", ".xml.gz"))]
                document_path = urlsplit(url).path.casefold()
                hint = 2 if re.search(r"collection|categor",document_path) else 3 if re.search(r"product|urun|ürün",document_path) else 4
                for child in sorted(candidates, key=page_priority):
                    urls[child] = None
                    priorities[child] = min(priorities.get(child,4),hint,page_priority(child)[0])
                if frontier:frontier.admit(candidates,hints=priorities)
                # Keep a diverse, prioritized sample across all parsed documents.
                urls = dict.fromkeys(balanced_candidates(urls,priorities))
            if frontier:frontier.attempted(url,kind='sitemap',success=True)
        except (ValueError, NetworkError, ET.ParseError, KeyError, TypeError, UnicodeError) as exc:
            if frontier:frontier.attempted(url,kind='sitemap',error='Sitemap okunamadı.')
            errors.append({"url": url, "reason": "Sitemap: " + str(exc)[:220]})
    return list(urls), {"status": "present" if documents else "missing", "urls": len(urls), "documents": documents, "documentsRead": len(visited), "maxDocuments": SITEMAP_MAX_DOCUMENTS, "maxDepth": SITEMAP_MAX_DEPTH,"urlPriorities":{url:priorities[url] for url in urls}}, errors


def _page_key(url):
    parsed = urlsplit(url)
    return (parsed.scheme.casefold(), parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80), parsed.path or "/", tuple(sorted(parse_qsl(parsed.query, keep_blank_values=True))))


def visible_text(html):
    soup = BeautifulSoup(html, "html.parser")
    for node in soup(["script", "style", "noscript"]):
        node.decompose()
    return soup.get_text(" ", strip=True)


def is_rendered_shell(html):
    soup = BeautifulSoup(html, "html.parser")
    # A short, complete static page is valid; only empty script-driven shells
    # require paid rendering. Text is measured without title/head metadata.
    body = soup.body or soup
    shell = bool(body.find(id=re.compile(r"^(?:root|app|__next|__nuxt)$", re.I)) or soup.find("script", src=True))
    for node in body(["script", "style", "noscript"]):
        node.decompose()
    return shell and len(body.get_text(" ", strip=True)) < 120


def _extracted_html(text, metadata):
    title = str(metadata.get("title") or metadata.get("og:title") or "")[:500]
    description = str(metadata.get("description") or "")[:1200]
    language = str(metadata.get("language") or "")[:30]
    paragraphs = "".join("<p>" + escape(part) + "</p>" for part in re.split(r"\n\s*\n", text)[:300] if part.strip())
    return (f'<html lang="{escape(language, quote=True)}"><head><title>{escape(title)}</title>'
            f'<meta name="description" content="{escape(description, quote=True)}"></head>'
            f'<body><main>{paragraphs}</main></body></html>').encode()


def fetch_html(url, *, fetch, json_fetch, config_loader, allow_extraction=False):
    """Normal HTTP first. Optional providers only recover a failure or empty SPA.

    The caller MUST check robots.can_fetch before calling this function and
    impose a per-crawl paid-extraction budget. No credentials appear in errors.
    """
    failure = None
    try:
        result = fetch(url, max_bytes=HTML_MAX_BYTES)
        content_type = result["headers"].get("content-type", "").casefold()
        if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
            raise ValueError("Sayfa HTML döndürmedi.")
        if not is_rendered_shell(result["body"]):
            return result, []
        failure = ValueError("Sayfa yalnız JavaScript kabuğu sunuyor; okunabilir içerik için SSR veya yapılandırılmış bir çıkarım sağlayıcısı gerekir.")
    except (NetworkError, ValueError) as exc:
        # Missing/deleted content is not a rendering failure. Spending API calls
        # cannot make a legitimate 404/410 page exist, and would hide bad links.
        if isinstance(exc,NetworkError) and re.search(r"\bHTTP\s+(?:404|410)\b",str(exc)):
            raise
        failure = exc
    if not allow_extraction:
        raise failure
    config = config_loader()
    warnings = []
    if config.get("firecrawlKey"):
        try:
            response = json_fetch("https://api.firecrawl.dev/v2/scrape", {"url": url, "formats": ["markdown", "html"], "onlyMainContent": True}, {"Authorization": "Bearer " + config["firecrawlKey"]}, timeout=30)
            data = response.get("data", {})
            metadata = data.get("metadata", {})
            source = metadata.get("sourceURL") or metadata.get("url")
            if response.get("success") is not True or not isinstance(source, str) or _page_key(source) != _page_key(url):
                raise ValueError("Kaynak URL bu sayfayla eşleşmiyor.")
            text = str(data.get("markdown") or "")[:80000]
            html = data.get("html")
            body = html.encode() if isinstance(html, str) and html else _extracted_html(text, metadata)
            if len(body) > HTML_MAX_BYTES or len(visible_text(body)) < 120:
                raise ValueError("Çıkarım yeterli doğrulanabilir içerik döndürmedi.")
            return {"url": source, "status": 200, "headers": {"content-type": "text/html; charset=utf-8"}, "body": body, "extraction": "firecrawl"}, warnings
        except (ValueError, NetworkError, TypeError, KeyError):
            warnings.append({"url": url, "reason": "Firecrawl ek çıkarımı doğrulanamadı."})
    if config.get("tavilyKey"):
        try:
            response = json_fetch("https://api.tavily.com/extract", {"urls": [url], "extract_depth": "advanced", "format": "markdown", "include_images": False}, {"Authorization": "Bearer " + config["tavilyKey"]}, timeout=30)
            result = next((item for item in response.get("results", []) if isinstance(item, dict) and isinstance(item.get("url"), str) and _page_key(item["url"]) == _page_key(url)), None)
            text = str(result.get("raw_content") or "")[:80000] if result else ""
            if len(text.strip()) < 120:
                raise ValueError("Çıkarım bu sayfa için yeterli içerik döndürmedi.")
            return {"url": result["url"], "status": 200, "headers": {"content-type": "text/html; charset=utf-8"}, "body": _extracted_html(text, {}), "extraction": "tavily_extract"}, warnings
        except (ValueError, NetworkError, TypeError, KeyError):
            warnings.append({"url": url, "reason": "Tavily ek çıkarımı doğrulanamadı."})
    details = " " + " ".join(item["reason"] for item in warnings) if warnings else ""
    raise ValueError(str(failure) + details)
