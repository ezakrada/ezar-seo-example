"""IdeaSoft Admin API katalog okuyucusu (OAuth 2.0, yalnızca okuma).

Belgelenen akış (https://ideasoft.dev/tr/getting-started/authentication):
- Yetkilendirme: ``GET {mağaza}/panel/auth?client_id&response_type=code&state&redirect_uri``
- Belirteç: ``POST {mağaza}/oauth/v2/token`` (form), ``grant_type=authorization_code|refresh_token``
- Erişim belirteci 24 saat, yenileme belirteci 2 ay geçerlidir ve her yenilemede değişir.
- Ürünler: ``GET /admin-api/products?page&limit&sort`` (``Authorization: Bearer``).

Ürün ve kategori alan adları resmi şemadan otomatik doğrulanamadığı için
eşleme birden çok olası alan adını dener ve eksik alanları boş bırakır.
"""
import json
import time
from urllib.parse import urlencode, urljoin

from ..network import NetworkError, request
from . import catalog

PAGE_SIZE = 100
MAX_PAGES = 200
TOKEN_PATH = "/oauth/v2/token"
AUTHORIZE_PATH = "/panel/auth"
PRODUCTS_PATH = "/admin-api/products"
CATEGORIES_PATH = "/admin-api/categories"


def authorize_url(base_url, client_id, state, redirect_uri):
    query = urlencode({"client_id": client_id, "response_type": "code", "state": state, "redirect_uri": redirect_uri})
    return base_url.rstrip("/") + AUTHORIZE_PATH + "?" + query


def _token_request(base_url, form):
    result = request(base_url.rstrip("/") + TOKEN_PATH, "POST", urlencode(form).encode(),
                     {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}, timeout=30)
    try:
        data = json.loads(result["body"])
    except (ValueError, UnicodeError) as exc:
        raise NetworkError("IdeaSoft belirteç yanıtı okunamadı.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("access_token"), str) or not isinstance(data.get("refresh_token"), str):
        raise NetworkError("IdeaSoft belirteç yanıtında erişim veya yenileme belirteci yok.")
    lifetime = data.get("expires_in") if isinstance(data.get("expires_in"), (int, float)) else 86400
    return {"accessToken": data["access_token"], "refreshToken": data["refresh_token"], "expiresAt": time.time() + float(lifetime)}


def exchange_code(base_url, client_id, client_secret, code, redirect_uri):
    return _token_request(base_url, {"grant_type": "authorization_code", "client_id": client_id, "client_secret": client_secret,
                                     "code": code, "redirect_uri": redirect_uri})


def refresh(base_url, client_id, client_secret, refresh_token):
    return _token_request(base_url, {"grant_type": "refresh_token", "client_id": client_id, "client_secret": client_secret,
                                     "refresh_token": refresh_token})


def _get(base_url, path, token, params):
    result = request(base_url.rstrip("/") + path + "?" + urlencode(params), "GET", None,
                     {"Authorization": "Bearer " + token, "Accept": "application/json"}, timeout=40)
    try:
        data = json.loads(result["body"])
    except (ValueError, UnicodeError) as exc:
        raise NetworkError("IdeaSoft geçerli JSON döndürmedi.") from exc
    if isinstance(data, dict):
        data = data.get("items", data.get("data", []))
    if not isinstance(data, list):
        raise NetworkError("IdeaSoft liste yanıtı beklenen biçimde değil.")
    return [item for item in data if isinstance(item, dict)]


def _pages(base_url, path, token, deadline):
    items, truncated = [], False
    for page in range(1, MAX_PAGES + 1):
        if time.monotonic() > deadline:
            truncated = True
            break
        batch = _get(base_url, path, token, {"page": page, "limit": PAGE_SIZE, "sort": "id"})
        items.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
    else:
        truncated = True
    return items, truncated


def _first(item, *keys):
    for key in keys:
        value = item.get(key)
        if value not in (None, "", [], {}):
            return value
    return ""


def _name(value):
    if isinstance(value, dict):
        return value.get("name") or value.get("title") or ""
    return value or ""


def _description(item):
    detail = item.get("detail")
    if isinstance(detail, dict):
        return _first(detail, "details", "detail", "description", "content")
    return _first(item, "detail", "details", "description", "longDescription")


def _url(store_url, pattern, slug, explicit):
    if isinstance(explicit, str) and explicit:
        return urljoin(store_url.rstrip("/") + "/", explicit)
    return store_url.rstrip("/") + pattern.replace("{slug}", slug) if slug else ""


def map_product(item, store_url, pattern="/urun/{slug}"):
    slug = str(_first(item, "slug", "seoSlug") or "")
    stock = _first(item, "stockAmount", "stock")
    price = _first(item, "price1", "price")
    images = item.get("images") if isinstance(item.get("images"), list) else []
    categories = [_name(entry) for entry in item.get("categories") or [] if _name(entry)] if isinstance(item.get("categories"), list) else []
    currency = item.get("currency")
    return catalog.product(
        id=item.get("id", ""), name=_first(item, "name", "fullName"), url=_url(store_url, pattern, slug, item.get("url")),
        slug=slug, seo_title=_first(item, "pageTitle", "metaTitle", "seoTitle"), meta_description=_first(item, "metaDescription"),
        description=_description(item), brand=_name(item.get("brand")), sku=_first(item, "sku", "barcode"), images=images,
        categories=categories, active=item.get("status", 1), stock=stock if isinstance(stock, (int, float)) else None,
        price=price if isinstance(price, (int, float)) else None,
        currency=(currency.get("abbr") if isinstance(currency, dict) else currency) or "TRY")


def map_category(item, store_url, pattern="/kategori/{slug}"):
    slug = str(_first(item, "slug") or "")
    parent = item.get("parent")
    return catalog.category(
        id=item.get("id", ""), name=_first(item, "name", "title"), url=_url(store_url, pattern, slug, item.get("url")), slug=slug,
        parent_id=parent.get("id") if isinstance(parent, dict) else parent, seo_title=_first(item, "pageTitle", "metaTitle"),
        meta_description=_first(item, "metaDescription"), description=_first(item, "description", "detail"), active=item.get("status", 1))


def fetch_catalog(config, access_token, time_budget=50):
    """Tüm ürünleri ve kategorileri okur. Sayfa veya süre sınırı aşılırsa ``truncated`` döner."""
    deadline = time.monotonic() + time_budget
    base, store = config["apiBaseUrl"], config["storeUrl"]
    raw_products, products_cut = _pages(base, PRODUCTS_PATH, access_token, deadline)
    try:
        raw_categories, categories_cut = _pages(base, CATEGORIES_PATH, access_token, deadline)
    except NetworkError:
        # Kategori yetkisi verilmemiş API tanımlarında ürün denetimi yine yapılabilir.
        raw_categories, categories_cut = [], True
    return {
        "products": [map_product(item, store, config.get("productUrlPattern") or "/urun/{slug}") for item in raw_products],
        "categories": [map_category(item, store, config.get("categoryUrlPattern") or "/kategori/{slug}") for item in raw_categories],
        "truncated": products_cut or categories_cut,
    }
