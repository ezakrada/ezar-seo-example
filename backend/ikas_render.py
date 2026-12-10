"""Standalone storefront documents; no credentials, network requests or CMS writes.

The caller owns publication and verifies the actual storefront response.  A
rendered document is never proof that ikas has made a file publicly available.
"""
from html import escape, unescape
import ipaddress
import json
import re
from datetime import datetime
from urllib.parse import urljoin, urlsplit, urlunsplit

import bleach
from bs4 import BeautifulSoup, Comment


_TAGS = {"p", "h2", "h3", "h4", "ul", "ol", "li", "a", "strong", "em", "b", "i", "blockquote", "br", "hr", "figure", "figcaption", "img", "table", "thead", "tbody", "tr", "th", "td", "code", "pre"}
_DROP = {"script", "style", "iframe", "object", "embed", "applet", "form", "input", "button", "select", "textarea", "noscript", "template", "svg", "math", "base", "meta", "link", "head"}
_LABELS = {"blog": "Yazı", "city": "Şehir rehberi", "page": "Rehber", "seo": "Rehber", "geo": "Rehber"}
_BAD_URL = re.compile(r"[\s\x00-\x1f\x7f<>\"'\\]")
_HOST = re.compile(r"(?=.{1,253}\Z)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


def _text(value):
    return str(value) if value is not None else ""


def _e(value):
    return escape(_text(value), quote=True)


def _plain(value):
    soup = BeautifulSoup(_text(value), "html.parser")
    for tag in list(soup.find_all(_DROP)):
        if tag.name:
            tag.decompose()
    return " ".join(soup.get_text(" ", strip=True).split())


def _https(value):
    """Validate a display URL syntactically, without DNS or network access."""
    value = unescape(_text(value)).strip()
    if not value or _BAD_URL.search(value):
        raise ValueError("Geçerli bir HTTPS adresi gerekli.")
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() != "https" or not parsed.hostname or parsed.username is not None or parsed.password is not None or parsed.port not in (None, 443):
            raise ValueError
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if not _HOST.fullmatch(host) or "." not in host or host in {"metadata.google.internal"} or host.endswith((".local", ".localhost", ".internal")):
                raise ValueError
        else:
            if not address.is_global:
                raise ValueError
        netloc = f"[{host}]" if ":" in host else host
        return urlunsplit(("https", netloc, parsed.path or "/", parsed.query, parsed.fragment))
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Geçerli bir HTTPS adresi gerekli.") from exc


def _origin(value):
    parsed = urlsplit(value)
    return parsed.scheme, parsed.hostname, parsed.port or 443


def _owned_url(value, home):
    target = _https(value)
    if _origin(target) != _origin(home) or urlsplit(target).fragment:
        raise ValueError("Yayın adresi sitenin kendi HTTPS alan adında olmalı.")
    return target


def _link(value, home):
    value = unescape(_text(value)).strip()
    if not value or _BAD_URL.search(value) or value.startswith("//"):
        return ""
    # No mailto, javascript, data, tel, custom schemes or protocol-relative URLs.
    try:
        return _https(urljoin(home, value))
    except ValueError:
        return ""


def _image(value):
    try:
        return _https(value)
    except ValueError:
        return ""


def _editorial_image(value, **observations):
    """Brand assets belong to site chrome, never an article's media slots."""
    from .editorial_media import unsuitable
    url = _image(value)
    return url if url and not unsuitable(url, **observations) else ""


def _allowed_attribute(tag, name, value):
    if tag == "a":
        return (name == "href" and bool(_image(value))) or name == "title"
    if tag == "img":
        if name == "src":
            return bool(_image(value))
        if name in ("width", "height"):
            return value.isascii() and value.isdigit() and 0 < int(value) <= 5000
        return name == "alt" or (name == "loading" and value == "lazy")
    return False


def _body(raw, home):
    # Parsing removes entire dangerous subtrees, rather than leaving script text.
    # Bleach is the final parser/allowlist boundary after any tree manipulation.
    soup = BeautifulSoup(_text(raw), "html.parser")
    for comment in soup.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()
    for tag in list(soup.find_all()):
        if tag.name and not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9:-]*", tag.name):
            tag.decompose()
    for tag in list(soup.find_all(_DROP)):
        if tag.name:
            tag.decompose()
    for heading in soup.find_all("h1"):
        heading.name = "h2"
    for anchor in soup.find_all("a"):
        href = _link(anchor.get("href", ""), home)
        if href:
            anchor["href"] = href
        else:
            anchor.attrs.pop("href", None)
    for image in soup.find_all("img"):
        src = _editorial_image(image.get("src", ""), alt=image.get("alt", ""))
        if not src:
            image.decompose()
            continue
        image["src"] = src
        image["loading"] = "lazy"
    for figure in soup.find_all('figure'):
        if not figure.find('img') and not figure.get_text(strip=True):
            figure.decompose()
    cleaned = bleach.clean(str(soup), tags=_TAGS, attributes=_allowed_attribute, protocols={"https"}, strip=True, strip_comments=True)
    # Only locally generated heading IDs are introduced after the final allowlist.
    document = BeautifulSoup(cleaned, "html.parser")
    headings = []
    for n, heading in enumerate(document.find_all(["h2", "h3"]), 1):
        label = heading.get_text(" ", strip=True)
        if label:
            ident = f"icerik-bolum-{n}"
            heading["id"] = ident
            headings.append((ident, label))
    return str(document), headings


_STYLE = """
:root{color-scheme:light;--ink:#18334e;--blue:#1764c0;--muted:#536b82;--line:#dce7f1;--paper:#fff;--wash:#f2f7fc}
*{box-sizing:border-box}html{scroll-behavior:smooth;scroll-padding-top:2rem}body{margin:0;background:var(--wash);color:var(--ink);font-family:ui-sans-serif,system-ui,-apple-system,'Segoe UI',sans-serif;line-height:1.75}a{color:var(--blue);text-underline-offset:.22em}a:focus-visible{outline:3px solid #1764c0;outline-offset:5px}header,main,footer{width:min(1120px,calc(100% - 48px));margin:auto}header{display:flex;align-items:center;justify-content:space-between;gap:24px;padding:23px 0;border-bottom:1px solid var(--line)}.brand{font-weight:750;text-decoration:none;font-size:1.05rem;max-width:55%;overflow-wrap:anywhere;color:var(--ink)}.nav{display:flex;gap:24px;font-size:.9rem}.nav a{text-decoration:none}.hero{padding:42px 0 30px;max-width:900px}.kind{display:inline-block;padding:3px 12px;background:#e2edfb;border-radius:7px;font-size:.8rem;font-weight:650;color:#20578f}h1{font-size:clamp(1.85rem,4vw,3rem);font-weight:750;line-height:1.2;letter-spacing:-.025em;margin:18px 0;overflow-wrap:anywhere;text-wrap:balance}.lead{font-size:clamp(1rem,1.7vw,1.15rem);max-width:72ch;color:var(--muted);margin:0}.layout{display:grid;grid-template-columns:minmax(0,1fr) 220px;gap:32px;align-items:start;padding-bottom:56px}.article{background:var(--paper);padding:clamp(22px,3.5vw,44px);border:1px solid var(--line);border-radius:14px;min-width:0}.prose{max-width:72ch;margin:auto;overflow-wrap:anywhere;font-size:1.05rem;line-height:1.85}.prose p{margin:0 0 1.2em}.prose h2,.prose h3,.prose h4{line-height:1.35;margin:1.8em 0 .7em;letter-spacing:-.015em}.prose>:first-child{margin-top:0}.prose h2{font-size:clamp(1.4rem,2.3vw,1.75rem);font-weight:750}.prose h3{font-size:clamp(1.15rem,1.9vw,1.35rem);font-weight:700}.prose h4{font-size:1.05rem}.prose ul,.prose ol{padding-left:1.5em;margin:0 0 1.4em}.prose li+li{margin-top:.5em}.prose img,.cover img{display:block;max-width:100%;height:auto;object-fit:contain;background:#fff}.prose img{max-height:460px;margin-inline:auto}.prose figure{margin:26px 0}.prose figcaption{font-size:.86rem;color:var(--muted)}.prose blockquote{margin:26px 0;border-left:3px solid var(--blue);padding:10px 0 10px 22px;color:var(--muted)}.prose table{display:block;overflow-x:auto;max-width:100%;border-collapse:collapse;margin:24px 0;font-size:.94rem}.prose td,.prose th{border:1px solid var(--line);padding:11px 14px;text-align:left;vertical-align:top;min-width:110px}.prose th{background:var(--wash)}.prose pre{overflow-x:auto;max-width:100%;padding:18px;background:var(--wash)}.prose code{font-size:.9em}.cover{margin:0 0 28px;overflow:hidden;border-radius:9px;background:#fff;border:1px solid var(--line)}.cover img{width:100%;height:clamp(220px,35vw,420px);object-fit:contain}.aside{font-size:.88rem;padding-top:16px;overflow-wrap:anywhere;position:sticky;top:24px}.aside h2{font-size:1rem;color:var(--ink);margin:0 0 16px}.aside ul{list-style:none;padding:0;margin:0;border-left:1px solid var(--line)}.aside li{margin:0;padding:0 0 13px 17px}.aside a{text-decoration:none}.aside a:hover{text-decoration:underline}.back{display:block;border-top:1px solid var(--line);margin-top:20px;padding-top:18px}.hub-list{margin:0 0 52px;border-top:1px solid var(--line)}.hub-item{display:grid;grid-template-columns:115px minmax(0,1fr);gap:24px;padding:28px 0;border-bottom:1px solid var(--line)}.hub-item h2{font-size:clamp(1.2rem,2.3vw,1.6rem);font-weight:700;line-height:1.35;margin:0 0 10px;overflow-wrap:anywhere}.hub-item h2 a{text-decoration:none;color:var(--ink)}.hub-item p{color:var(--muted);max-width:72ch;margin:0;font-size:1rem}.hub-type{color:#20578f;font-size:.85rem;padding-top:5px}.empty{padding:28px 0;color:var(--muted)}footer{border-top:1px solid var(--line);padding:24px 0 32px;color:var(--muted);font-size:.85rem;display:flex;justify-content:space-between;gap:20px;overflow-wrap:anywhere}.probe-note{border:1px solid var(--line);padding:12px 18px;border-radius:8px;font-size:.9rem;max-width:72ch;margin-bottom:24px}
@media(max-width:800px){.layout{grid-template-columns:1fr;gap:24px}.aside{order:2;position:static;border-top:1px solid var(--line);padding-top:24px}.hero{padding-top:28px}.hub-item{grid-template-columns:1fr;gap:8px}.nav{gap:14px;font-size:.8rem}header,main,footer{width:calc(100% - 32px)}footer{flex-direction:column}.article{padding:22px 18px;border-radius:10px}.prose{font-size:1rem;line-height:1.8}.cover img{height:260px}.brand{font-size:.9rem}}@media(max-width:360px){header{gap:12px}.nav{gap:10px}.cover img{height:220px}}@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}
"""


def _shell(site, title, description, canonical, content_id, body, *, noindex=False, og_type="website"):
    home = _https(site.get("url"))
    name = _text(site.get("name")).strip() or urlsplit(home).hostname
    return f'''<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title)}</title><meta name="description" content="{_e(description)}">
<meta name="robots" content="{'noindex, nofollow' if noindex else 'index, follow'}">
<meta name="ezar-seo-content-id" content="{_e(content_id)}"><link rel="canonical" href="{_e(canonical)}">
<meta name="ezar-seo-editorial-version" content="2">
<meta property="og:type" content="{og_type}"><meta property="og:title" content="{_e(title)}"><meta property="og:description" content="{_e(description)}"><meta property="og:url" content="{_e(canonical)}"><meta property="og:site_name" content="{_e(name)}">
<style>{_STYLE}</style></head><body>{body}<footer><span>{_e(name)}</span><a href="{_e(home)}">Web sitesine dön</a></footer></body></html>'''


def _header(site, home, hub):
    name = _text(site.get("name")).strip() or urlsplit(home).hostname
    return f'<header><a class="brand" href="{_e(home)}">{_e(name)}</a><nav class="nav" aria-label="Ana gezinme"><a href="{_e(home)}">Ana sayfa</a><a href="{_e(hub)}">İçerik merkezi</a></nav></header>'


def article_structured_data(site, item, public_url):
    """Describe only this real document; authors, ratings and regions stay absent."""
    home = _https(site.get("url"))
    target = _owned_url(public_url, home)
    title = _plain(item.get("title")).strip()
    if not title or item.get("type") not in {"blog","city","page","seo","geo"} or item.get("noindex") or item.get("status") in {"draft","pending","scheduled","rejected"}:
        return []
    article = {"@context":"https://schema.org","@type":"BlogPosting" if item.get("type")=="blog" else "Article","@id":target+"#article","mainEntityOfPage":target,"url":target,"headline":title}
    # The same site name is rendered in the visible header. Connect the
    # article to that publisher without inventing a human author or an office.
    publisher_name = _plain(site.get("name")).strip()
    if publisher_name:
        article["publisher"] = {"@type":"Organization","@id":home.rstrip('/')+"/#organization","name":publisher_name,"url":home}
    for source, field in (("publishedAt","datePublished"),("modifiedAt","dateModified")):
        try:
            value = datetime.fromisoformat(str(item.get(source," ")).replace("Z","+00:00"))
            if value.tzinfo and value.year>=1970:
                article[field] = value.isoformat()
        except (ValueError,TypeError):
            pass
    cover = _editorial_image(item.get("coverImage"))
    if cover:
        article["image"] = [cover]
    description = _plain(item.get("metaDescription") or item.get("excerpt"))
    if description:
        article["description"] = description[:600]
    breadcrumbs = {"@context":"https://schema.org","@type":"BreadcrumbList","@id":target+"#breadcrumbs","itemListElement":[{"@type":"ListItem","position":1,"name":"Ana sayfa","item":home},{"@type":"ListItem","position":2,"name":title,"item":target}]}
    return [article,breadcrumbs]


def structured_data_script(site, item, public_url):
    values = article_structured_data(site,item,public_url)
    if not values:
        return ""
    # JSON strings containing closing script tags must remain data in HTML.
    value = json.dumps(values,ensure_ascii=False,separators=(",", ":")).replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026").replace("\u2028","\\u2028").replace("\u2029","\\u2029")
    return '<script id="ezar-seo-structured-data" type="application/ld+json">'+value+'</script>'


def render_article(site, item, content_id, public_url, hub_url, *, probe=False, tracking_markup=""):
    """Render one full HTML document; caller must keep drafts out of public FILEs."""
    home = _https(site.get("url"))
    public_url = _owned_url(public_url, home)
    hub_url = _owned_url(hub_url, home)
    if not _text(content_id).strip():
        raise ValueError("İçerik kimliği gerekli.")
    if item.get("status") in {"draft", "pending", "scheduled", "rejected"} and not probe:
        raise ValueError("Taslak içerik herkese açık belge olarak oluşturulamaz.")
    if site.get("id") is not None and item.get("siteId") is not None and str(site["id"]) != str(item["siteId"]):
        raise ValueError("İçerik başka bir siteye ait.")
    title = _text(item.get("title")).strip()
    if not title:
        raise ValueError("İçerik başlığı gerekli.")
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    meta_title = _text(item.get("metaTitle") or meta.get("title") or title).strip()
    excerpt = _plain(item.get("excerpt"))
    description = _plain(item.get("metaDescription") or meta.get("description") or excerpt or title)
    safe_body, headings = _body(item.get("html", ""), public_url)
    cover = _editorial_image(item.get("coverImage", ""))
    label = _LABELS.get(item.get("type"), "Rehber")
    toc = "".join(f'<li><a href="#{_e(ident)}">{_e(text)}</a></li>' for ident, text in headings)
    lead = f'<p class="lead">{_e(excerpt)}</p>' if excerpt else ""
    inline_covers = [image for image in BeautifulSoup(safe_body, 'html.parser').find_all('img') if image.get('src') == cover]
    figure = f'<figure class="cover"><img src="{_e(cover)}" alt="{_e(title)}" width="1200" height="675" decoding="async"></figure>' if cover and not inline_covers else ""
    note = '<p class="probe-note">Bu sayfa teknik yayın kontrolü için hazırlanmıştır.</p>' if probe else ""
    body = _header(site, home, hub_url) + f'''<main><section class="hero"><span class="kind">{_e(label)}</span><h1>{_e(title)}</h1>{lead}</section>
<div class="layout"><article class="article" data-ezar-seo-id="{_e(content_id)}">{note}{figure}<div class="prose">{safe_body}</div></article>
<aside class="aside" aria-label="İçerik gezinmesi">{'<h2>Bu yazıda</h2><ul>' + toc + '</ul>' if toc else ''}<a class="back" href="{_e(hub_url)}">Tüm içerikleri incele</a></aside></div></main>'''
    document = _shell(site, meta_title, description, public_url, content_id, body, noindex=probe or bool(item.get("noindex")), og_type="article")
    if cover:
        document = document.replace('</head>', f'<meta property="og:image" content="{_e(cover)}"><meta name="twitter:card" content="summary_large_image"><meta name="twitter:image" content="{_e(cover)}"></head>', 1)
    if not probe:
        document = document.replace("</head>",structured_data_script(site,item,public_url)+"</head>",1)
        if tracking_markup and not item.get('noindex'):
            document = document.replace('</body>',tracking_markup+'</body>',1)
    return document


def render_hub(site, items, hub_url):
    """List only verified public rows belonging to this storefront origin/site."""
    home = _https(site.get("url"))
    hub_url = _owned_url(hub_url, home)
    rows, seen = [], set()
    for item in items:
        if not isinstance(item, dict) or item.get("verified") is not True or item.get("status") != "published" or item.get("noindex"):
            continue
        if site.get("id") is not None and item.get("siteId") is not None and str(site["id"]) != str(item["siteId"]):
            continue
        try:
            url = _owned_url(item.get("url") or item.get("publicUrl"), home)
        except ValueError:
            continue
        title = _text(item.get("title")).strip()
        if not title or url in seen or url == hub_url:
            continue
        seen.add(url)
        label = _LABELS.get(item.get("type"), "Rehber")
        excerpt = _plain(item.get("excerpt"))[:320]
        rows.append(f'<article class="hub-item"><span class="hub-type">{_e(label)}</span><div><h2><a href="{_e(url)}">{_e(title)}</a></h2>{"<p>" + _e(excerpt) + "</p>" if excerpt else ""}</div></article>')
    content = "".join(rows) or '<p class="empty">Henüz yayınlanmış içerik bulunmuyor.</p>'
    body = _header(site, home, hub_url) + f'<main><section class="hero"><h1>İçerik merkezi</h1></section><section class="hub-list" aria-label="Yayınlanan içerikler">{content}</section></main>'
    name = _text(site.get("name")).strip() or urlsplit(home).hostname
    sitemap = sitemap_settings(site)
    sitemap_url = _owned_url(home.rstrip('/') + '/' + sitemap['fileName'], home)
    label = 'Site haritası' if sitemap['format'] == 'text' else 'XML site haritası'
    body += f'<section class="hub-list" aria-label="Site haritası"><p><a href="{_e(sitemap_url)}">{label}</a></p></section>'
    document = _shell(site, f"İçerik merkezi | {name}", "Yayınlanan yazılar ve rehberler.", hub_url, "ezar-seo-hub-index", body)
    return document.replace('</head>', f'<link rel="sitemap" type="{sitemap["mime"]}" href="{_e(sitemap_url)}"></head>', 1)


def sitemap_settings(site):
    value = site.get('ikasSitemapFormat', 'xml')
    if value not in ('xml', 'text'):
        raise ValueError('Desteklenen sitemap biçimi seçilmelidir.')
    return {'format':value, 'fileName':'ezar-seo-sitemap.txt' if value == 'text' else 'ezar-seo-sitemap.xml',
            'mime':'text/plain' if value == 'text' else 'application/xml',
            'keyPrefix':'sitemap-text:' if value == 'text' else 'sitemap:'}


def sitemap_urls(site, items, hub_url, *, hub_verified):
    """Return only explicitly verified own public documents, in stable order."""
    home = _https(site.get('url'))
    entries = {}
    if hub_verified is True:
        entries[_owned_url(hub_url, home)] = None
    for item in items:
        if not isinstance(item, dict) or item.get('verified') is not True or item.get('status') != 'published' or item.get('noindex') or item.get('probe') or item.get('kind') == 'probe':
            continue
        meta = item.get('meta') if isinstance(item.get('meta'), dict) else {}
        if re.search(r'\b(?:noindex|none)\b', str(meta.get('robots', '')), re.I):
            continue
        if item.get('type') not in {'blog','city','page','seo','geo'} or str(item.get('siteId', site.get('id'))) != str(site.get('id')):
            continue
        try:
            url = _owned_url(item.get('url') or item.get('publicUrl'), home)
        except ValueError:
            continue
        date = None
        for field in ('modifiedAt', 'publishedAt'):
            try:
                value = datetime.fromisoformat(str(item.get(field, '')).replace('Z', '+00:00'))
                if value.tzinfo and value.year >= 1970:
                    date = value.isoformat()
                    break
            except (ValueError, TypeError):
                pass
        if url not in entries or date and (entries[url] is None or date > entries[url]):
            entries[url] = date
    if len(entries) > 50000:
        raise ValueError('Sitemap güvenli URL sınırını aşıyor; eksik harita yayınlanmadı.')
    return entries


def render_sitemap(site, items, hub_url, *, hub_verified):
    from xml.sax.saxutils import escape as xml_escape
    entries = sitemap_urls(site, items, hub_url, hub_verified=hub_verified)
    values = ''.join('<url><loc>' + xml_escape(url) + '</loc>' + ('<lastmod>' + xml_escape(entries[url]) + '</lastmod>' if entries[url] else '') + '</url>' for url in sorted(entries))
    document = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + values + '</urlset>\n'
    if len(document.encode('utf-8')) > 2_000_000:
        raise ValueError('Sitemap güvenli belge sınırını aşıyor; eksik harita yayınlanmadı.')
    return document


def render_text_sitemap(site, items, hub_url, *, hub_verified):
    document = '\n'.join(sorted(sitemap_urls(site, items, hub_url, hub_verified=hub_verified))) + '\n'
    if len(document.encode('utf-8')) > 2_000_000:
        raise ValueError('Sitemap güvenli belge sınırını aşıyor; eksik harita yayınlanmadı.')
    return document
