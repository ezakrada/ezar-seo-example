"""Site-scoped ikas FILE publishing. Unknown create outcomes are never retried blindly."""
import hashlib
import json
import math
import re
import secrets
import time
from datetime import datetime, timezone
from urllib.parse import quote, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from .db import db, dump, now
from .network import NetworkError, json_request, request

OAUTH_URL = "https://api.myikas.com/api/admin/oauth/token"
GRAPHQL_URL = "https://api.myikas.com/api/v2/admin/graphql"
HUB_FILE = "ezar-seo-bilgi-merkezi.html"
STORE_QUERY = """query EZAR.TRStorefronts { listStorefront {
  id name deleted salesChannelId domains { name isDefault }
  routings { domain deleted }
} }"""
PRODUCT_QUERY = """query EZAR.TRProducts($pagination: PaginationInput) {
  listProduct(pagination: $pagination) { count hasNext page limit data {
    id name description shortDescription deleted metaData { slug }
    salesChannels { id status }
  } }
}"""
FILE_FIELDS = "id fileName contentType storefrontId updatedAt"
CREATE_QUERY = "mutation EZAR.TRCreate($input: CreateStorefrontJSScriptInput!) { createStorefrontJSScript(input: $input) { " + FILE_FIELDS + " } }"
UPDATE_QUERY = "mutation EZAR.TRUpdate($input: UpdateStorefrontJSScriptInput!) { updateStorefrontJSScript(input: $input) { " + FILE_FIELDS + " } }"


class UncertainPublication(ValueError):
    """An upstream write may exist; an operator must reconcile its identity."""


def _engine():
    from . import engine
    return engine


def _origin(url):
    try:
        value = urlsplit(url)
        if value.scheme != "https" or not value.hostname or value.username or value.password or value.port not in (None, 443):
            raise ValueError
        return value.scheme, value.hostname.lower().encode("idna").decode(), 443
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("İkas için geçerli bir HTTPS mağaza adresi gerekir.") from None


def _host(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = urlsplit(value if "://" in value else "https://" + value)
        if parsed.username or parsed.password or parsed.port not in (None, 80, 443):
            return None
        return parsed.hostname.lower().encode("idna").decode() if parsed.hostname else None
    except (ValueError, UnicodeError):
        return None


def _auth_mode(site):
    mode = site.get("ikasAuthMode", "oauth")
    if mode not in ("oauth", "mcp"):
        raise ValueError("Geçerli bir İkas kimlik doğrulama yöntemi seçin.")
    return mode


def _credentials(site):
    values = site.get("_secrets", {})
    _origin(site.get("url"))
    if _auth_mode(site) == "mcp":
        token = values.get("ikasMcpToken")
        if not isinstance(token, str) or not token.strip() or len(token) > 4096 or any(ord(char) < 33 or ord(char) > 126 for char in token.strip()):
            raise ValueError("Geçerli İkas MCP erişim anahtarını kaydedin.")
        return "mcp", token.strip()
    client_id, client_secret = values.get("ikasClientId"), values.get("ikasClientSecret")
    if not isinstance(client_id, str) or not client_id.strip() or not isinstance(client_secret, str) or not client_secret.strip():
        raise ValueError("İkas Client ID ve Client Secret bilgilerini kaydedin.")
    return client_id.strip(), client_secret.strip()


def _fingerprint(site):
    client_id, client_secret = _credentials(site)
    if _auth_mode(site) == "mcp":
        return hashlib.sha256(dump({"mode": "mcp", "siteId": site["id"], "origin": _origin(site["url"]), "token": client_secret, "storefrontId": site.get("ikasStorefrontId", "")}).encode()).hexdigest()
    # Preserve existing verified OAuth connections when adding the new mode.
    return hashlib.sha256(dump([site["id"], _origin(site["url"]), client_id, client_secret, site.get("ikasStorefrontId", "")]).encode()).hexdigest()


def _configuration_snapshot(site):
    credentials = site.get("_secrets", {})
    return hashlib.sha256(dump([site["id"], site.get("url"), site.get("connectionType"), site.get("ikasStorefrontId"), _auth_mode(site), credentials.get("ikasClientId"), credentials.get("ikasClientSecret"), credentials.get("ikasMcpToken"), site.get('ikasSitemapFormat','xml')]).encode()).hexdigest()


def _save_connection_if_current(site_id, snapshot, **updates):
    from .security import decrypt
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT data,secrets FROM sites WHERE id=?", (site_id,)).fetchone()
        if not row:
            return False
        data = json.loads(row["data"])
        credentials = json.loads(row["secrets"])
        current = {**data, "id": site_id, "_secrets": {key: decrypt(credentials[key]) for key in ("ikasClientId", "ikasClientSecret", "ikasMcpToken") if credentials.get(key)}}
        if _configuration_snapshot(current) != snapshot:
            return False
        data.update(updates)
        con.execute("UPDATE sites SET data=? WHERE id=?", (dump(data), site_id))
        return True


def _assert_current(site):
    current = _engine().get_site(site["id"], True)
    if _configuration_snapshot(current) != _configuration_snapshot(site):
        raise ValueError("İkas ayarları işlem sırasında değişti; güncel bilgilerle yeniden başlatın.")
    return current


def connection_ready(site):
    try:
        state = site.get("ikasConnection", {})
        return bool(site.get("connectionType") == "ikas" and site.get("ikasStorefrontId") and state.get("verified") is True and state.get("fingerprint") == _fingerprint(site) and state.get("storefrontId") == site["ikasStorefrontId"])
    except (ValueError, KeyError, TypeError):
        return False


def file_ready(site):
    try:
        state = site.get("ikasPublication", {})
        return bool(connection_ready(site) and state.get("state") == "verified" and state.get("verified") is True and state.get("fingerprint") == _fingerprint(site))
    except (ValueError, KeyError, TypeError):
        return False


class Client:
    def __init__(self, site):
        self.auth_mode = _auth_mode(site)
        client_id, client_secret = _credentials(site)
        self.client_id = client_id if self.auth_mode == "oauth" else ""
        self.client_secret = client_secret if self.auth_mode == "oauth" else ""
        self.mcp_token = client_secret if self.auth_mode == "mcp" else ""
        self.storefront_id = site.get("ikasStorefrontId", "")
        self.token = None
        self.expires_at = 0

    def access_token(self):
        # The merchant's MCP access token is also accepted by the official
        # GraphQL v2 endpoint. It requires no OAuth client-credentials exchange.
        if self.auth_mode == "mcp":
            return self.mcp_token
        if self.token and time.monotonic() < self.expires_at:
            return self.token
        body = urlencode({"grant_type": "client_credentials", "client_id": self.client_id, "client_secret": self.client_secret}).encode()
        try:
            result = request(OAUTH_URL, "POST", body, {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}, timeout=20, max_bytes=100_000)
            data = json.loads(result["body"])
            token = data.get("access_token")
            ttl = float(data.get("expires_in", 0))
            if not isinstance(token, str) or not token or not math.isfinite(ttl) or ttl <= 0:
                raise ValueError
        except Exception:
            raise NetworkError("İkas kimlik doğrulaması başarısız; uygulama bilgilerini ve izinlerini kontrol edin.") from None
        self.token = token
        self.expires_at = time.monotonic() + max(0, min(ttl, 86400) - min(60, ttl / 10))
        return token

    def gql(self, query, variables=None):
        try:
            result = json_request(GRAPHQL_URL, {"query": query, "variables": variables or {}}, {"Authorization": "Bearer " + self.access_token()}, timeout=20)
            if not isinstance(result, dict) or result.get("errors") or not isinstance(result.get("data"), dict):
                raise ValueError
            return result["data"]
        except Exception:
            # Provider messages can echo inputs, HTML or credentials. Never surface them.
            raise NetworkError("İkas API isteği doğrulanamadı; uygulama izinlerini ve bağlantıyı kontrol edin.") from None

    def file(self, data, html, script_id=None):
        payload = {"contentType": "FILE", "fileName": data["fileName"], "name": "EZAR.TR SEO " + data["contentId"], "scriptContent": html, "storefrontId": self.storefront_id, "isHighPriority": False}
        operation, query = "createStorefrontJSScript", CREATE_QUERY
        if script_id:
            payload["id"] = script_id
            operation, query = "updateStorefrontJSScript", UPDATE_QUERY
        record = self.gql(query, {"input": payload}).get(operation)
        if not isinstance(record, dict) or not isinstance(record.get("id"), str) or not record["id"]:
            raise NetworkError("İkas FILE kayıt kimliği döndürmedi.")
        if any(record.get(key) != expected for key, expected in (("contentType", "FILE"), ("fileName", data["fileName"]), ("storefrontId", self.storefront_id))):
            raise NetworkError("İkas FILE yanıtı hedef mağaza ve dosyayla eşleşmiyor.")
        if script_id and record["id"] != script_id:
            raise NetworkError("İkas güncellemesi farklı bir kayıt kimliği döndürdü.")
        self.last_file_record = {'updatedAt': record.get('updatedAt')}
        return record["id"]


def test_connection(site_id):
    site = _engine().get_site(site_id, True)
    snapshot = _configuration_snapshot(site)
    try:
        stores = Client(site).gql(STORE_QUERY).get("listStorefront")
        if not isinstance(stores, list) or len(stores) > 200:
            raise ValueError("İkas mağaza listesi geçerli değil.")
        visible, matches = [], []
        site_host = _origin(site["url"])[1]
        for store in stores:
            if not isinstance(store, dict) or store.get("deleted") or not isinstance(store.get("id"), str):
                continue
            domains = set()
            for domain in store.get("domains") or []:
                if isinstance(domain, dict) and not domain.get("deleted"):
                    candidate = _host(domain.get("name"))
                    if candidate:
                        domains.add(candidate)
            for routing in store.get("routings") or []:
                if isinstance(routing, dict) and not routing.get("deleted"):
                    candidate = _host(routing.get("domain"))
                    if candidate:
                        domains.add(candidate)
            safe = {"id": store["id"], "name": str(store.get("name", ""))[:200], "domains": sorted(domains)}
            visible.append(safe)
            if site_host in domains:
                matches.append((safe, store.get("salesChannelId")))
        chosen = site.get("ikasStorefrontId", "")
        eligible = [entry for entry in matches if not chosen or entry[0]["id"] == chosen]
        if len(eligible) != 1:
            raise ValueError("Seçilen İkas mağazası bu alan adını doğrulamıyor; doğru mağaza/kanalı seçin.")
        selected, sales_channel = eligible[0]
        site["ikasStorefrontId"] = selected["id"]
        state = {"verified": True, "storefronts": visible, "storefrontId": selected["id"], "salesChannelId": sales_channel, "verifiedAt": now(), "message": "İkas erişimi ve mağaza alan adı doğrulandı; FILE yayını ayrıca test edilmelidir.", "fingerprint": _fingerprint(site)}
        if not _save_connection_if_current(site_id, snapshot, ikasStorefrontId=selected["id"], ikasConnection=state, status="connected", lastConnection=now(), connectionError=None):
            raise ValueError("İkas ayarları bağlantı testi sırasında değişti; güncel bilgilerle testi yeniden başlatın.")
        return {"ok": True, "message": state["message"], "ikasConnection": state}
    except Exception as exc:
        message = str(exc) if isinstance(exc, ValueError) and not isinstance(exc, NetworkError) else "İkas bağlantısı doğrulanamadı; uygulama bilgilerini, mağazayı ve izinleri kontrol edin."
        _save_connection_if_current(site_id, snapshot, ikasConnection={"verified": False, "storefronts": [], "storefrontId": site.get("ikasStorefrontId", ""), "message": message}, status="error", connectionError=message)
        raise ValueError(message) from None


def inventory(site):
    if not connection_ready(site):
        raise ValueError("Önce İkas bağlantısını ve mağaza alan adını doğrulayın.")
    client, items, seen = Client(site), [], set()
    channel = site["ikasConnection"].get("salesChannelId")
    if not channel:
        raise ValueError("İkas satış kanalı kimliği doğrulanamadı.")
    started = time.monotonic()
    for page in range(1, 11):
        result = client.gql(PRODUCT_QUERY, {"pagination": {"page": page, "limit": 100}}).get("listProduct")
        if not isinstance(result, dict) or not isinstance(result.get("data"), list) or len(result["data"]) > 100:
            raise ValueError("İkas ürün envanteri geçerli değil.")
        for product in result["data"]:
            if not isinstance(product, dict) or not product.get("id") or product["id"] in seen:
                raise ValueError("İkas ürün sayfalaması yinelenen veya geçersiz kayıt döndürdü.")
            seen.add(product["id"])
            if product.get("deleted") or not any(isinstance(c, dict) and c.get("id") == channel and c.get("status") == "VISIBLE" for c in product.get("salesChannels") or []):
                continue
            slug = (product.get("metaData") or {}).get("slug")
            if not isinstance(slug, str) or not slug or len(slug) > 500 or any(c in slug for c in "/\\?#") or slug in (".", ".."):
                continue
            items.append({"url": site["url"].rstrip("/") + "/" + quote(slug, safe="-._~"), "title": str(product.get("name", ""))[:500], "text": BeautifulSoup(str(product.get("description") or product.get("shortDescription") or ""), "html.parser").get_text(" ", strip=True)[:20000], "type": "product", "source": "ikas", "meta": {"ikasProductId": product["id"]}, "image": ""})
        if result.get("hasNext") is False:
            break
        if not result["data"] or page == 10 or time.monotonic() - started > 60:
            raise ValueError("İkas kataloğu tarama sınırını aşıyor; kısmi katalog tamamlanmış sayılmadı.")
    items.extend({"url": row["url"], "title": row["item"]["title"], "text": BeautifulSoup(row["item"]["html"], "html.parser").get_text(" ", strip=True)[:20000], "type": row["item"]["type"], "source": "ikas", "meta": {}, "image": row["item"].get("coverImage", "")} for row in _verified_articles(site))
    return items


def _row(site_id, key):
    with db() as con:
        row = con.execute("SELECT * FROM ikas_publications WHERE site_id=? AND publication_key=?", (site_id, key)).fetchone()
    return {**dict(row), "data": json.loads(row["data"])} if row else None


def _save_row(site_id, key, data, status):
    with db() as con:
        con.execute("UPDATE ikas_publications SET data=?,status=?,updated_at=? WHERE site_id=? AND publication_key=?", (dump(data), status, now(), site_id, key))


def _claim(site, key, payload, data):
    digest = hashlib.sha256(dump(payload).encode()).hexdigest()
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        old = con.execute("SELECT * FROM ikas_publications WHERE site_id=? AND publication_key=?", (site["id"], key)).fetchone()
        if not old:
            if data["kind"] == "content":
                for existing in con.execute("SELECT data FROM ikas_publications WHERE site_id=?", (site["id"],)):
                    previous = json.loads(existing["data"])
                    if previous.get("kind") == "content" and previous.get("item", {}).get("slug") == data["item"]["slug"]:
                        raise ValueError("Bu slug başka bir yayın kaydına ait; mevcut dosya değiştirilmedi.")
            if data["kind"] in ("hub", "sitemap"):
                for existing in con.execute("SELECT publication_key,data FROM ikas_publications WHERE site_id=?", (site["id"],)):
                    previous = json.loads(existing["data"])
                    if previous.get("fileName") == data["fileName"] and existing["publication_key"] != key:
                        raise ValueError("Bu mağazanın Bilgi Merkezi dosyası önceki bağlantıda kayıtlı. Mevcut FILE kaydı mağazada uzlaştırılmadan ikinci indeks dosyası oluşturulmaz.")
            con.execute("INSERT INTO ikas_publications(site_id,publication_key,payload_hash,data,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)", (site["id"], key, digest, dump(data), "creating", now(), now()))
            return data, True
        if old["payload_hash"] != digest:
            raise ValueError("İkas idempotency anahtarı farklı bir gövdeyle tekrar kullanılamaz.")
        old_data = json.loads(old["data"])
        if old_data.get("fingerprint") != _fingerprint(site):
            raise ValueError("Eski yayın kaydı farklı İkas bağlantısına ait; yeniden bağlama incelenmelidir.")
        if old_data.get("scriptId"):
            return old_data, False
        con.execute("UPDATE ikas_publications SET status='uncertain',updated_at=? WHERE site_id=? AND publication_key=?", (now(), site["id"], key))
    raise UncertainPublication("Önceki İkas oluşturma işleminin sonucu belirsiz; ikinci kayıt oluşturulmadı. Kaydı mağazada kontrol ederek uzlaştırın.")


def _create(site, client, key, data, html):
    _assert_current(site)
    try:
        data["scriptId"] = client.file(data, html)
        version = getattr(client, 'last_file_record', {}).get('updatedAt')
        if version is not None:
            data['nativeUpdatedAt'] = version
    except Exception:
        _save_row(site["id"], key, data, "uncertain")
        raise UncertainPublication("İkas FILE oluşturma sonucu belirsiz; güvenli uzlaştırma yapılmadan tekrar oluşturulmayacak.") from None
    data["phase"] = "created"
    _save_row(site["id"], key, data, "created")
    return data


def _verify_html(site, url, content_id, title, expected_text, *, require_noindex=False):
    if _origin(url) != _origin(site["url"]):
        raise ValueError("Yayın URL'si bu mağazaya ait değil.")
    try:
        result = request(url, timeout=20, max_bytes=2_000_000)
        headers = result["headers"]
        if result["status"] != 200 or result['url'] != url or _origin(result["url"]) != _origin(site["url"]) or "text/html" not in headers.get("content-type", "").lower() or "attachment" in headers.get("content-disposition", "").lower():
            raise ValueError
        soup = BeautifulSoup(result["body"], "html.parser")
        marker = soup.find("meta", attrs={"name": "ezar-seo-content-id"})
        canonical = soup.find("link", rel="canonical")
        if not marker or marker.get("content") != content_id or len(soup.find_all('link',rel='canonical')) != 1 or not canonical or canonical.get("href") != url:
            raise ValueError
        if not require_noindex:
            directives = [str(node.get('content','')) for node in soup.find_all('meta') if str(node.get('name','')).lower() in ('robots','googlebot','bingbot')]
            directives.append(headers.get('x-robots-tag',''))
            if any(re.search(r'\b(?:noindex|none)\b',value,re.I) for value in directives):
                raise ValueError
        if require_noindex:
            robots = soup.find("meta", attrs={"name": re.compile(r"^robots$", re.I)})
            if not robots or "noindex" not in re.split(r"[\s,]+", str(robots.get("content", "")).casefold()):
                raise ValueError
        normalize = lambda value: " ".join(str(value).casefold().split())
        h1 = soup.find("h1")
        for tag in soup(["script", "style", "template", "noscript"]):
            tag.decompose()
        sample = normalize(BeautifulSoup(expected_text, "html.parser").get_text(" ", strip=True))[:180]
        if not h1 or normalize(h1.get_text(" ", strip=True)) != normalize(title) or not sample or sample not in normalize(soup.get_text(" ", strip=True)):
            raise ValueError
        return soup
    except Exception:
        raise NetworkError("İkas kaydı alındı; doğru içerik, canonical ve HTML sunumu henüz canlıda doğrulanamadı. Yayılma sonrası yeniden kontrol edilecek.") from None


def _set_probe(site_id, state, **fields):
    result = {"state": state, "verified": state == "verified", **fields}
    current = _engine().get_site(site_id, True)
    if not connection_ready(current) or fields.get("fingerprint") != _fingerprint(current) or not _save_connection_if_current(site_id, _configuration_snapshot(current), ikasPublication=result):
        raise ValueError("İkas ayarları yayın testi sırasında değişti; güncel bilgilerle yeniden başlatın.")
    return result


def _probe_progress(data):
    phase = data.get("phase", "creating")
    return {"phase": phase, "createHtmlVerified": phase in ("updating", "await_update", "verified"), "updateHtmlVerified": phase == "verified"}


def probe(site_id):
    from .ikas_render import render_article
    site = _engine().get_site(site_id, True)
    if not connection_ready(site):
        raise ValueError("Önce İkas bağlantısı ve mağaza alan adı doğrulanmalıdır.")
    fingerprint = _fingerprint(site)
    _set_probe(site_id, "running", fingerprint=fingerprint)
    key = "probe:" + fingerprint
    old = _row(site_id, key)
    if old:
        data = old["data"]
        if not data.get("scriptId"):
            _save_row(site_id, key, data, "uncertain")
            _set_probe(site_id, "uncertain", fingerprint=fingerprint, url=data.get("url"), lastError="Önceki test oluşturma sonucu belirsiz; mağazada uzlaştırma gerekir.", **_probe_progress(data))
            raise UncertainPublication("İkas test dosyası oluşturma sonucu belirsiz; ikinci dosya oluşturulmadı.")
    else:
        token = secrets.token_hex(12)
        data = {"kind": "probe", "fingerprint": fingerprint, "fileName": "ezar-seo-kontrol-" + token + ".html", "contentId": "ezar-seo-kontrol-" + token, "phase": "creating", "title": "SEO bağlantısı teknik kontrolü", "firstText": "Bu noindex teknik doğrulama kaydı mağazaya yeni bir hizmet veya ürün iddiası eklemez. İlk aşama kontrol kimliği " + token, "secondText": "Bu noindex teknik doğrulama kaydı aynı dosyanın güncellenmiş içeriğini doğrular. Güncelleme aşaması kontrol kimliği " + token}
        data["url"] = site["url"].rstrip("/") + "/" + data["fileName"]
        data, _ = _claim(site, key, {"fingerprint": fingerprint}, data)
    client = Client(site)
    hub_url = site["url"].rstrip("/") + "/" + HUB_FILE
    def html(stage):
        return render_article(site, {"title": data["title"], "html": "<p>" + data[stage] + "</p>", "type": "page"}, data["contentId"], data["url"], hub_url, probe=True)
    try:
        if not data.get("scriptId"):
            data = _create(site, client, key, data, html("firstText"))
        if data["phase"] == "created":
            _verify_html(site, data["url"], data["contentId"], data["title"], data["firstText"], require_noindex=True)
            data["phase"] = "updating"
            _save_row(site_id, key, data, "updating")
        if data["phase"] == "updating":
            _assert_current(site)
            client.file(data, html("secondText"), data["scriptId"])
            data["phase"] = "await_update"
            _save_row(site_id, key, data, "created")
        _verify_html(site, data["url"], data["contentId"], data["title"], data["secondText"], require_noindex=True)
        data["phase"] = "verified"
        _save_row(site_id, key, data, "verified")
        return _set_probe(site_id, "verified", fingerprint=fingerprint, url=data["url"], verifiedAt=now(), message="İkas FILE oluşturma, aynı kaydı güncelleme ve gerçek HTML sunumu doğrulandı.", **_probe_progress(data))
    except UncertainPublication:
        _set_probe(site_id, "uncertain", fingerprint=fingerprint, url=data["url"], lastError="İkas test oluşturma sonucu belirsiz; mağazada uzlaştırma gerekir.", **_probe_progress(data))
        raise
    except NetworkError as exc:
        message = "İlk HTML doğrulandı; ikas kaydı güncellendi fakat güncel HTML hedef URL’de henüz görünmüyor. Güncel HTML doğrulanmadan test tamamlanmaz." if data.get("phase") == "await_update" else str(exc)
        _set_probe(site_id, "pending", fingerprint=fingerprint, url=data["url"], lastError=message, **_probe_progress(data))
        raise NetworkError(message) from None
    except Exception:
        _set_probe(site_id, "error", fingerprint=fingerprint, url=data["url"], lastError="İkas yayın testi tamamlanamadı.", **_probe_progress(data))
        raise ValueError("İkas yayın testi tamamlanamadı.") from None


def publish(site, item, idempotency):
    from .ikas_render import render_article
    if not file_ready(site):
        raise ValueError("Gerçek İkas yayını için bu bağlantıya ait başarılı FILE testi gerekir.")
    if not isinstance(idempotency, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,128}", idempotency):
        raise ValueError("Geçerli bir yayın idempotency anahtarı gerekir.")
    if item.get("status") != "published" or item.get("siteId", site["id"]) != site["id"]:
        raise ValueError("Yalnız bu siteye ait, yayın için onaylanmış içerik aktarılabilir.")
    slug, kind = item.get("slug"), item.get("type")
    if not isinstance(slug, str) or len(slug) > 160 or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug) or kind not in ("blog", "city", "page"):
        raise ValueError("İkas yayın türü veya slug geçerli değil.")
    if not isinstance(item.get("title"), str) or not item["title"].strip() or not isinstance(item.get("html"), str) or not item["html"].strip() or len(item["html"].encode()) > 800_000:
        raise ValueError("İkas içeriğinin başlığı/gövdesi eksik veya boyutu geçersiz.")
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    payload = {key: item.get(key) for key in ("type", "slug", "title", "html", "excerpt", "coverImage", "publishedAt")}
    payload.update(metaTitle=item.get("metaTitle") or meta.get("title"), metaDescription=item.get("metaDescription") or meta.get("description"), status="published")
    if payload["publishedAt"]:
        try:
            datetime.fromisoformat(payload["publishedAt"])
        except (ValueError, TypeError):
            raise ValueError("İkas yayın tarihi geçerli ISO-8601 olmalıdır.") from None
    if len(dump(payload).encode()) > 1_048_576:
        raise ValueError("İkas yayın gövdesi 1 MiB sınırını aşıyor.")
    suffix = hashlib.sha256((site["id"] + idempotency).encode()).hexdigest()[:12]
    content_id = "ezar-seo-" + kind + "-" + suffix
    file_name = "ezar-seo-" + kind + "-" + slug[:120] + "-" + suffix + ".html"
    data = {"kind": "content", "fingerprint": _fingerprint(site), "fileName": file_name, "contentId": content_id, "url": site["url"].rstrip("/") + "/" + file_name, "item": payload, "siteId": site["id"], "verified": False}
    # Validate local tracking configuration before claiming a remote operation.
    # An invalid collector must not strand an unattempted CREATE as uncertain.
    from .performance import tracking_snippet
    tracking_markup = tracking_snippet(site, idempotency, data["url"])
    data, first = _claim(site, idempotency, payload, data)
    if first:
        html = render_article(site, payload, content_id, data["url"], site["url"].rstrip("/") + "/" + HUB_FILE, tracking_markup=tracking_markup)
        data = _create(site, Client(site), idempotency, data, html)
    return {"ok": True, "item": {"id": data["contentId"], "url": data["url"], "title": data["item"]["title"], "type": kind, "slug": slug, "status": "published"}, "duplicate": not first, "publicLive": False, "requiresVerification": True}


def _verified_articles(site):
    with db() as con:
        rows = con.execute("SELECT data FROM ikas_publications WHERE site_id=? AND status='verified'", (site["id"],)).fetchall()
    fingerprint = _fingerprint(site)
    return [value for value in (json.loads(r["data"]) for r in rows) if value.get("kind") == "content" and value.get("verified") is True and value.get("fingerprint") == fingerprint and value.get('item',{}).get('status')=='published' and not value.get('item',{}).get('noindex') and not re.search(r'\b(?:noindex|none)\b',str(value.get('item',{}).get('meta',{}).get('robots','')),re.I)]


def _external_hub_items(site, hub, native_urls):
    """Reconcile existing real articles before replacing an adopted hub.

    A menu link or a JavaScript route is not proof of a published article.
    Transient errors stop the write, while definite missing pages and empty
    application shells are excluded. Previously verified entries are checked
    again even if a different publisher removed them from the current hub.
    """
    result = request(hub["url"], timeout=20, max_bytes=2_000_000)
    headers = result["headers"]
    if result["status"] != 200 or _origin(result["url"]) != _origin(site["url"]) or "text/html" not in headers.get("content-type", "").lower() or "attachment" in headers.get("content-disposition", "").lower():
        raise NetworkError("Mevcut İkas içerik listesi okunamadı; eski bağlantılar korunmadan liste değiştirilmedi.")
    document = BeautifulSoup(result["body"], "html.parser")
    canonical = document.find("link", rel="canonical")
    marker = document.find("meta", attrs={"name": "ezar-seo-content-id"})
    if not canonical or canonical.get("href") != hub["url"] or not marker or marker.get("content") != "ezar-seo-hub-index":
        raise NetworkError("Mevcut İkas içerik listesinin kimliği doğrulanamadı; dosya değiştirilmedi.")
    candidates = {}

    def candidate(href, title):
        if not isinstance(href, str) or not href or len(href) > 2000:
            return
        target = urljoin(hub["url"], href)
        try:
            parsed = urlsplit(target)
            if _origin(target) != _origin(site["url"]) or parsed.query or parsed.fragment or parsed.path in ("", "/") or target == hub["url"] or target in native_urls:
                return
        except ValueError:
            return
        candidates[target] = str(title or "")[:500]

    for item in hub.get("externalItems", []):
        if isinstance(item, dict) and item.get("verified") is True and item.get("siteId") == site["id"]:
            candidate(item.get("url"), item.get("title"))
    # Both the native renderer and Gemini's prior hub use article cards. Do
    # not ingest header/footer navigation, social profiles or fabricated URLs.
    for anchor in document.select("article h2 a[href], article h3 a[href], .ezar-seo-blog-hub__card h2 a[href]"):
        candidate(anchor.get("href"), anchor.get_text(" ", strip=True))
    if len(candidates) > 100:
        raise ValueError("Mevcut içerik listesi güvenli uzlaştırma sınırını aşıyor; dosya değiştirilmedi.")
    verified, started = [], time.monotonic()
    for target in candidates:
        if time.monotonic() - started > 60:
            raise NetworkError("Mevcut yazıların doğrulanması tamamlanmadı; liste değiştirilmeden yeniden denenecek.")
        try:
            page = request(target, timeout=15, max_bytes=2_000_000)
        except NetworkError as exc:
            if re.search(r"\bHTTP (?:404|410)\b", str(exc)):
                continue
            raise NetworkError("Mevcut bir yazı geçici olarak doğrulanamadı; bağlantıları korumak için liste değiştirilmedi.") from None
        if page["status"] in (404, 410):
            continue
        if page["status"] != 200:
            raise NetworkError("Mevcut bir yazının durumu doğrulanamadı; liste değiştirilmedi.")
        try:
            if _origin(page["url"]) != _origin(site["url"]):
                continue
        except ValueError:
            continue
        page_headers = page["headers"]
        if "text/html" not in page_headers.get("content-type", "").lower() or "attachment" in page_headers.get("content-disposition", "").lower():
            continue
        article = BeautifulSoup(page["body"], "html.parser")
        canonical = article.find("link", rel="canonical")
        h1 = article.find("h1")
        robots_value = ','.join(str(node.get('content','')) for node in article.find_all('meta') if str(node.get('name','')).lower() in ('robots','googlebot','bingbot'))
        if not canonical or canonical.get("href") != target or not h1 or not h1.get_text(" ", strip=True) or re.search(r'\b(?:noindex|none)\b',robots_value + ',' + page_headers.get('x-robots-tag',''),re.I):
            continue
        title = h1.get_text(" ", strip=True)[:500]
        for tag in article(["script", "style", "template", "noscript", "nav", "header", "footer", "aside"]):
            tag.decompose()
        body = article.find("article") or article.find("main")
        if not body or len(body.get_text(" ", strip=True)) < 100:
            continue
        lead = body.find("p")
        verified.append({"siteId": site["id"], "url": target, "title": title, "excerpt": lead.get_text(" ", strip=True)[:320] if lead else "", "type": "blog", "status": "published", "verified": True, "verifiedAt": now(), "source": "existing_public_html"})
    return verified


def _sync_hub(site):
    from .ikas_render import render_hub
    _assert_current(site)
    fingerprint = _fingerprint(site)
    key = "hub:" + fingerprint
    old = _row(site["id"], key)
    lease = secrets.token_hex(12)
    articles = _verified_articles(site)
    items = [{**value["item"], "id": value["contentId"], "siteId": site["id"], "url": value["url"], "verified": True, "status": "published"} for value in articles]
    external_items = _external_hub_items(site, old["data"], {item["url"] for item in items}) if old and old["data"].get("scriptId") else []
    items.extend(external_items)
    if old and old["data"].get("scriptId"):
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            current = con.execute("SELECT data,status,updated_at FROM ikas_publications WHERE site_id=? AND publication_key=?", (site["id"], key)).fetchone()
            if not current or current["updated_at"] != old["updated_at"]:
                raise NetworkError("İkas içerik listesi doğrulama sırasında değişti; güncel liste yeniden okunacak.")
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(current["updated_at"])).total_seconds()
            if current["status"] == "updating" and age < 90:
                raise NetworkError("İkas içerik listesi başka bir işte güncelleniyor; yeniden kontrol gerekir.")
            claimed = json.loads(current["data"])
            claimed["lease"] = lease
            con.execute("UPDATE ikas_publications SET status='updating',data=?,updated_at=? WHERE site_id=? AND publication_key=?", (dump(claimed), now(), site["id"], key))
            old["data"] = claimed
    data = {"kind": "hub", "fingerprint": fingerprint, "fileName": HUB_FILE, "contentId": "ezar-seo-hub-" + hashlib.sha256(site["id"].encode()).hexdigest()[:12], "url": site["url"].rstrip("/") + "/" + HUB_FILE}
    html = render_hub(site, items, data["url"])
    html_hash = hashlib.sha256(html.encode()).hexdigest()
    if not old:
        # _create persists this hash together with the successful remote ID.
        # Without that ID an unknown CREATE still remains non-repeatable.
        data["submittedHtmlHash"] = html_hash
        data, first = _claim(site, key, {"fingerprint": fingerprint}, data)
        if not first:
            raise NetworkError("İkas içerik listesi başka bir işlemde kaydedildi; mevcut kayıt yeniden kontrol edilecek.")
        data = _create(site, Client(site), key, data, html)
    else:
        data = old["data"]
        if not data.get("scriptId"):
            _save_row(site["id"], key, data, "uncertain")
            raise UncertainPublication("İkas indeks dosyası oluşturma sonucu belirsiz; tekrar oluşturulmadı.")
        _assert_current(site)
        data["externalItems"] = external_items
        # Re-uploading an identical body during CDN propagation can restart
        # upstream publishing. A recorded successful submission only needs a
        # public GET; a changed body or unknown UPDATE can use this known ID.
        if data.get("submittedHtmlHash") != html_hash:
            Client(site).file(data, html, data["scriptId"])
            data["submittedHtmlHash"] = html_hash
        _save_row(site["id"], key, data, "created")
    document = _verify_html(site, data["url"], "ezar-seo-hub-index", "İçerik merkezi", items[0]["title"] if items else "Henüz yayınlanmış içerik bulunmuyor.")
    public_links = {anchor.get("href") for anchor in document.find_all("a", href=True)}
    if any(value["url"] not in public_links for value in items):
        raise NetworkError("İkas içerik listesi güncel yayınların tümünü henüz göstermiyor.")
    data.update(verified=True, verifiedAt=now())
    _save_row(site["id"], key, data, "verified")
    return {"state": "verified", "url": data["url"], "count": len(items)}


def refresh_hub(site_id, *, expected_fingerprint=None):
    """Retry a known storefront hub independently of already published articles.

    Jobs carry the originating configuration fingerprint.  A job surviving a
    credential change must never acquire authority over the replacement store.
    _sync_hub retains the existing journal's uncertain-create boundary.
    """
    site = _engine().get_site(site_id, True)
    fingerprint = _fingerprint(site)
    if expected_fingerprint is not None and fingerprint != expected_fingerprint:
        raise ValueError("İkas içerik listesi işi eski bağlantıya ait; yeni mağazada işlem yapılmadı.")
    if not file_ready(site):
        raise ValueError("İkas içerik listesi için güncel API bağlantısı ve FILE doğrulaması gerekir.")
    snapshot = _configuration_snapshot(site)
    hub, failure = _discovery_state(site)
    if not _save_connection_if_current(site_id, snapshot, ikasHub=hub):
        raise ValueError("İkas ayarları liste kontrolü sırasında değişti; eski sonuç kullanılmadı.")
    if failure is not None:
        raise failure
    return hub


def _discovery_state(site):
    """Keep both discovery tasks independent of an already verified article."""
    fingerprint = _fingerprint(site)
    failure = None
    try:
        hub = _sync_hub(site)
    except Exception as exc:
        failure = exc
        state = 'uncertain' if isinstance(exc, UncertainPublication) else 'pending' if isinstance(exc, NetworkError) else 'error'
        hub = {'state': state, 'error': 'Makale doğrulandı; İkas içerik merkezi henüz doğrulanamadı. Yayın durumu korunuyor.'}
    if hub['state'] == 'uncertain':
        sitemap = {'state': 'pending', 'verified': False, 'retryable': False, 'error': 'İçerik merkezi CREATE sonucu uzlaştırılmadan sitemap başlatılmaz.'}
    else:
        try:
            from .ikas_discovery import sync
            sitemap = sync(site)
        except Exception as exc:
            state = 'uncertain' if isinstance(exc, UncertainPublication) else 'pending' if isinstance(exc, NetworkError) else 'error'
            from .ikas_render import sitemap_settings
            settings = sitemap_settings(site)
            sitemap = {'state': state, 'verified': False, 'retryable': isinstance(exc, NetworkError), 'url': site['url'].rstrip('/') + '/' + settings['fileName'], 'format':settings['format'], 'error': 'Sitemap CREATE sonucu belirsiz; ikinci dosya oluşturulmayacak.' if state == 'uncertain' else 'İkas sitemap henüz doğrulanmadı; mevcut yazılar yayında kalıyor.'}
            if failure is None:
                failure = exc
    hub.update(fingerprint=fingerprint, sitemap=sitemap)
    return hub, failure


def mark_verified(site, itemid, target):
    _assert_current(site)
    if not file_ready(site):
        raise ValueError("İkas bağlantısı veya FILE doğrulaması değişti.")
    with db() as con:
        rows = con.execute("SELECT publication_key,data FROM ikas_publications WHERE site_id=?", (site["id"],)).fetchall()
    matches = [(r["publication_key"], json.loads(r["data"])) for r in rows if json.loads(r["data"]).get("contentId") == itemid]
    if len(matches) != 1:
        raise ValueError("Bu siteye ait yayın kaydı bulunamadı.")
    key, data = matches[0]
    if data.get("kind") != "content" or data.get("url") != target or data.get("fingerprint") != _fingerprint(site):
        raise ValueError("Yayın kimliği, URL veya İkas bağlantısı eşleşmiyor.")
    _verify_html(site, target, itemid, data["item"]["title"], data["item"]["html"])
    data.update(verified=True, verifiedAt=now(), status="published", verifiedItemHash=hashlib.sha256(dump(data['item']).encode()).hexdigest())
    _save_row(site["id"], key, data, "verified")
    hub, _ = _discovery_state(site)
    if not _save_connection_if_current(site["id"], _configuration_snapshot(site), ikasHub=hub):
        raise ValueError("İkas ayarları liste kontrolü sırasında değişti; eski sonuç kullanılmadı.")
    return {"verified": True, "url": target, "hub": hub}
