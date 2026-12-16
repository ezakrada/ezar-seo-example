"""E-ticaret bağlantılarının ve katalog anlık görüntülerinin saklanması.

Kimlik bilgileri (IdeaSoft istemci sırrı ve belirteçleri, Ticimax üye kodu)
yalnızca ``security.encrypt`` ile şifrelenmiş olarak saklanır ve hiçbir API
yanıtında geri döndürülmez.
"""
import hashlib
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit

from ..db import db, dump, now
from ..network import NetworkError, validate_url
from ..security import decrypt, encrypt
from . import catalog, demo_catalog, ideasoft, marketplace, ticimax

PLATFORMS = ("ticimax", "ideasoft")
STATE_TTL = 600
SECRET_FIELDS = {"ideasoft": ("clientId", "clientSecret"), "ticimax": ("memberCode",)}


class CommerceError(ValueError):
    pass


class NotFound(LookupError):
    pass


def example_mode():
    return os.getenv("SEO_EXAMPLE_MODE", "1") == "1"


def init_schema():
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS commerce_connections(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,platform TEXT NOT NULL,data TEXT NOT NULL,secrets TEXT NOT NULL DEFAULT '{}',created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS commerce_snapshots(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,platform TEXT NOT NULL,source TEXT NOT NULL,data TEXT NOT NULL,truncated INTEGER NOT NULL DEFAULT 0,synced_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS marketplace_rules(site_id TEXT PRIMARY KEY REFERENCES sites(id) ON DELETE CASCADE,data TEXT NOT NULL,updated_at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS commerce_oauth_states(state_hash TEXT PRIMARY KEY,site_id TEXT NOT NULL REFERENCES sites(id) ON DELETE CASCADE,expires REAL NOT NULL);
        """)


def _site(con, site_id):
    row = con.execute("SELECT id,data FROM sites WHERE id=?", (site_id,)).fetchone()
    if not row:
        raise NotFound("Site bulunamadı.")
    return {**json.loads(row["data"]), "id": row["id"]}


def _row(con, site_id):
    row = con.execute("SELECT * FROM commerce_connections WHERE site_id=?", (site_id,)).fetchone()
    if not row:
        return None
    return {"platform": row["platform"], "data": json.loads(row["data"]), "secrets": json.loads(row["secrets"]), "updatedAt": row["updated_at"]}


def _public(row):
    if not row:
        return {"platform": None, "configured": False}
    stored = row["secrets"]
    fields = {key: bool(stored.get(key)) for key in SECRET_FIELDS[row["platform"]]}
    view = {"platform": row["platform"], "apiBaseUrl": row["data"].get("apiBaseUrl"), "updatedAt": row["updatedAt"], "credentials": fields}
    if row["platform"] == "ideasoft":
        view["productUrlPattern"] = row["data"].get("productUrlPattern", "/urun/{slug}")
        view["categoryUrlPattern"] = row["data"].get("categoryUrlPattern", "/kategori/{slug}")
        view["authorized"] = bool(stored.get("refreshToken"))
        view["configured"] = all(fields.values()) and view["authorized"]
    else:
        view["configured"] = all(fields.values())
    return view


def _validate_base(site, platform, value):
    value = str(value or site["url"]).strip().rstrip("/")
    try:
        parsed, _ = validate_url(value, require_https=True)
    except NetworkError as exc:
        raise CommerceError("API adresi geçersiz: " + str(exc)) from exc
    site_host = urlsplit(site["url"]).hostname or ""
    host = parsed.hostname or ""
    bare = lambda name: name[4:] if name.startswith("www.") else name  # noqa: E731
    allowed = bare(host) == bare(site_host) or (platform == "ideasoft" and host.endswith(".myideasoft.com"))
    if not allowed:
        raise CommerceError("API adresi sitenin kendi alan adı olmalıdır" + (" veya *.myideasoft.com altında bulunmalıdır." if platform == "ideasoft" else "."))
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise CommerceError("API adresi yalnızca mağazanın kök adresi olmalıdır (ör. https://magaza.com).")
    return value


def _pattern(value, default):
    value = (value or default).strip()
    if not re.fullmatch(r"/[A-Za-z0-9/_.-]*\{slug\}[A-Za-z0-9/_.-]*", value) or len(value) > 120:
        raise CommerceError("URL kalıbı / ile başlamalı ve {slug} içermelidir (ör. /urun/{slug}).")
    return value


def connection(site_id):
    init_schema()
    with db() as con:
        _site(con, site_id)
        return _public(_row(con, site_id))


def save_connection(site_id, payload):
    init_schema()
    if not isinstance(payload, dict):
        raise CommerceError("Bağlantı bilgisi geçersiz.")
    platform = payload.get("platform")
    if platform not in PLATFORMS:
        raise CommerceError("Platform ticimax veya ideasoft olmalıdır.")
    allowed = {"platform", "apiBaseUrl", "productUrlPattern", "categoryUrlPattern", *SECRET_FIELDS[platform]}
    if set(payload) - allowed:
        raise CommerceError("Beklenmeyen alanlar: " + ", ".join(sorted(set(payload) - allowed)))
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        site = _site(con, site_id)
        existing = _row(con, site_id)
        same = existing and existing["platform"] == platform
        data = {"apiBaseUrl": _validate_base(site, platform, payload.get("apiBaseUrl", existing["data"].get("apiBaseUrl") if same else ""))}
        if platform == "ideasoft":
            data["productUrlPattern"] = _pattern(payload.get("productUrlPattern", existing["data"].get("productUrlPattern") if same else None), "/urun/{slug}")
            data["categoryUrlPattern"] = _pattern(payload.get("categoryUrlPattern", existing["data"].get("categoryUrlPattern") if same else None), "/kategori/{slug}")
        stored = dict(existing["secrets"]) if same else {}
        if same and data["apiBaseUrl"] != existing["data"].get("apiBaseUrl"):
            # Belirteçler eski adrese verilmişti; yeni adrese taşınmaz.
            for key in ("accessToken", "refreshToken", "expiresAt"):
                stored.pop(key, None)
        for key in SECRET_FIELDS[platform]:
            if key in payload and payload[key] not in (None, ""):
                value = payload[key]
                if not isinstance(value, str) or len(value.strip()) < 4 or len(value) > 500 or re.search(r"[\s\x00-\x1f\x7f]", value.strip()):
                    raise CommerceError("Kimlik bilgisi boşluk içermeyen geçerli bir metin olmalıdır.")
                stored[key] = encrypt(value.strip())
                if platform == "ideasoft":
                    stored.pop("refreshToken", None)
                    stored.pop("accessToken", None)
        stamp = now()
        con.execute("INSERT INTO commerce_connections VALUES(?,?,?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET platform=excluded.platform,data=excluded.data,secrets=excluded.secrets,updated_at=excluded.updated_at",
                    (site_id, platform, dump(data), dump(stored), stamp, stamp))
    return connection(site_id)


def delete_connection(site_id):
    init_schema()
    with db() as con:
        _site(con, site_id)
        con.execute("DELETE FROM commerce_connections WHERE site_id=?", (site_id,))
        con.execute("DELETE FROM commerce_oauth_states WHERE site_id=?", (site_id,))


def _secret(row, key):
    value = row["secrets"].get(key)
    return decrypt(value) if value else ""


def _state_hash(state):
    return hashlib.sha256(state.encode()).hexdigest()


def redirect_uri():
    origin = os.getenv("SEO_ORIGIN", "").rstrip("/")
    if not origin:
        raise CommerceError("SEO_ORIGIN tanımlanmalıdır; IdeaSoft geri dönüş adresi bu adresten oluşturulur.")
    return origin + "/public/commerce/ideasoft/callback"


def start_ideasoft_authorization(site_id):
    init_schema()
    with db() as con:
        _site(con, site_id)
        row = _row(con, site_id)
        if not row or row["platform"] != "ideasoft" or not row["secrets"].get("clientId"):
            raise CommerceError("Önce IdeaSoft istemci kimliğini ve sırrını kaydedin.")
        state = secrets.token_urlsafe(32)
        con.execute("DELETE FROM commerce_oauth_states WHERE expires<?", (time.time(),))
        con.execute("INSERT INTO commerce_oauth_states VALUES(?,?,?)", (_state_hash(state), site_id, time.time() + STATE_TTL))
        return {"authorizeUrl": ideasoft.authorize_url(row["data"]["apiBaseUrl"], _secret(row, "clientId"), state, redirect_uri()),
                "redirectUri": redirect_uri(), "expiresInSeconds": STATE_TTL}


def complete_ideasoft_authorization(state, code):
    """Geri dönüşte durumu tek kullanımlık olarak tüketir ve kodu hemen belirtece çevirir."""
    init_schema()
    if not isinstance(state, str) or not isinstance(code, str) or not 10 <= len(state) <= 200 or not 1 <= len(code) <= 2000:
        raise CommerceError("Yetkilendirme yanıtı eksik.")
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        found = con.execute("SELECT site_id,expires FROM commerce_oauth_states WHERE state_hash=?", (_state_hash(state),)).fetchone()
        con.execute("DELETE FROM commerce_oauth_states WHERE state_hash=?", (_state_hash(state),))
    if not found or found["expires"] < time.time():
        raise CommerceError("Yetkilendirme isteğinin süresi doldu veya geçersiz; panelden yeniden başlatın.")
    site_id = found["site_id"]
    with db() as con:
        row = _row(con, site_id)
    if not row or row["platform"] != "ideasoft":
        raise CommerceError("IdeaSoft bağlantısı bulunamadı.")
    tokens = ideasoft.exchange_code(row["data"]["apiBaseUrl"], _secret(row, "clientId"), _secret(row, "clientSecret"), code, redirect_uri())
    _store_tokens(site_id, tokens)
    return site_id


def _store_tokens(site_id, tokens):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = _row(con, site_id)
        if not row:
            raise CommerceError("IdeaSoft bağlantısı kaldırılmış.")
        stored = dict(row["secrets"])
        stored.update(accessToken=encrypt(tokens["accessToken"]), refreshToken=encrypt(tokens["refreshToken"]), expiresAt=tokens["expiresAt"])
        con.execute("UPDATE commerce_connections SET secrets=?,updated_at=? WHERE site_id=?", (dump(stored), now(), site_id))


def _ideasoft_token(site_id, row):
    if row["secrets"].get("accessToken") and float(row["secrets"].get("expiresAt") or 0) > time.time() + 120:
        return _secret(row, "accessToken")
    if not row["secrets"].get("refreshToken"):
        raise CommerceError("IdeaSoft yetkilendirmesi gerekli; panelden 'IdeaSoft ile yetkilendir' adımını tamamlayın.")
    tokens = ideasoft.refresh(row["data"]["apiBaseUrl"], _secret(row, "clientId"), _secret(row, "clientSecret"), _secret(row, "refreshToken"))
    _store_tokens(site_id, tokens)
    return tokens["accessToken"]


def sync(site_id):
    """Kataloğu okur ve anlık görüntü olarak saklar. Örnek kipte kurgusal katalog kullanılır."""
    init_schema()
    with db() as con:
        site = _site(con, site_id)
        row = _row(con, site_id)
    if example_mode():
        result, platform, source = demo_catalog.load(), (row or {}).get("platform") or "example", "example"
    else:
        if not row:
            raise CommerceError("Önce Ticimax veya IdeaSoft bağlantısını kaydedin.")
        platform, source = row["platform"], row["platform"]
        config = {**row["data"], "storeUrl": site["url"]}
        try:
            if platform == "ideasoft":
                result = ideasoft.fetch_catalog(config, _ideasoft_token(site_id, row))
            else:
                member_code = _secret(row, "memberCode")
                if not member_code:
                    raise CommerceError("Ticimax üye kodu kaydedilmemiş.")
                result = ticimax.fetch_catalog(config, member_code)
        except NetworkError as exc:
            raise CommerceError(str(exc)) from exc
    data = {"products": result["products"], "categories": result["categories"]}
    stamp = now()
    with db() as con:
        con.execute("INSERT INTO commerce_snapshots VALUES(?,?,?,?,?,?) ON CONFLICT(site_id) DO UPDATE SET platform=excluded.platform,source=excluded.source,data=excluded.data,truncated=excluded.truncated,synced_at=excluded.synced_at",
                    (site_id, platform, source, dump(data), int(bool(result.get("truncated"))), stamp))
    return snapshot_summary(site_id)


def _snapshot(site_id):
    init_schema()
    with db() as con:
        _site(con, site_id)
        row = con.execute("SELECT * FROM commerce_snapshots WHERE site_id=?", (site_id,)).fetchone()
    if not row:
        return None
    return {"platform": row["platform"], "source": row["source"], "syncedAt": row["synced_at"], "truncated": bool(row["truncated"]), **json.loads(row["data"])}


def snapshot_summary(site_id):
    snap = _snapshot(site_id)
    if not snap:
        return {"synced": False}
    return {"synced": True, "platform": snap["platform"], "source": snap["source"], "syncedAt": snap["syncedAt"],
            "truncated": snap["truncated"], "products": len(snap["products"]), "categories": len(snap["categories"])}


def audit(site_id):
    snap = _snapshot(site_id)
    if not snap:
        return {"synced": False, "summary": None, "issues": []}
    return {"synced": True, "syncedAt": snap["syncedAt"], "source": snap["source"], "truncated": snap["truncated"],
            **catalog.audit(snap["products"], snap["categories"])}


def products(site_id, query="", limit=50):
    snap = _snapshot(site_id)
    if not snap:
        return []
    needle = catalog.tr_lower(query or "").strip()
    found = [item for item in snap["products"] if not needle or needle in catalog.tr_lower(item["name"]) or needle == catalog.tr_lower(item["sku"])]
    return found[:max(1, min(int(limit), 200))]


def product(site_id, product_id):
    snap = _snapshot(site_id)
    for item in (snap or {}).get("products", []):
        if item["id"] == product_id:
            return item
    raise NotFound("Ürün son katalog görüntüsünde bulunamadı; kataloğu yeniden eşitleyin.")


def _overrides(con, site_id):
    row = con.execute("SELECT data FROM marketplace_rules WHERE site_id=?", (site_id,)).fetchone()
    return json.loads(row["data"]) if row else {}


def marketplace_rules(site_id):
    init_schema()
    with db() as con:
        _site(con, site_id)
        return {"profiles": marketplace.profiles(_overrides(con, site_id))}


def save_marketplace_rules(site_id, payload):
    """Sitenin satıcı panelinde gördüğü sınırları kaydeder. Boş nesne varsayılanlara döndürür."""
    init_schema()
    cleaned = marketplace.clean_overrides(payload)
    with db() as con:
        _site(con, site_id)
        if cleaned:
            con.execute("INSERT INTO marketplace_rules VALUES(?,?,?) ON CONFLICT(site_id) DO UPDATE SET data=excluded.data,updated_at=excluded.updated_at",
                        (site_id, dump(cleaned), now()))
        else:
            con.execute("DELETE FROM marketplace_rules WHERE site_id=?", (site_id,))
    return marketplace_rules(site_id)


def _limits(site_id):
    init_schema()
    with db() as con:
        _site(con, site_id)
        return marketplace.profiles(_overrides(con, site_id))


def marketplace_preview(site_id, payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("productId"), str):
        raise CommerceError("productId gereklidir.")
    markets = payload.get("marketplaces")
    if markets is not None and (not isinstance(markets, list) or not all(isinstance(item, str) for item in markets) or len(markets) > len(marketplace.PROFILES)):
        raise CommerceError("marketplaces bir pazaryeri listesi olmalıdır.")
    limits = _limits(site_id)
    return marketplace.preview(product(site_id, payload["productId"]), markets or None, limits)


def marketplace_validate(site_id, payload):
    if not isinstance(payload, dict):
        raise CommerceError("Doğrulanacak içerik gönderilmelidir.")
    fields = {key: payload.get(key, "") for key in ("marketplace", "title", "description", "brand")}
    if not all(isinstance(value, str) for value in fields.values()) or len(fields["title"]) > 1000 or len(fields["description"]) > 30000:
        raise CommerceError("Başlık ve açıklama metin olmalı; başlık 1000, açıklama 30000 karakteri geçemez.")
    return marketplace.validate(fields["marketplace"], fields["title"], fields["description"], fields["brand"], _limits(site_id))
