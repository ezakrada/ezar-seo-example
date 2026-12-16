"""E-ticaret katalog denetimi, Ticimax/IdeaSoft eşlemeleri ve API uçları."""
import json
import time

import pytest

from conftest import HEADERS
from backend.commerce import catalog, demo_catalog, ideasoft, store, ticimax


def _codes(result):
    return {issue["code"]: issue for issue in result["issues"]}


# --- Denetim kuralları -------------------------------------------------------

def test_demo_catalog_audit_finds_expected_issues():
    data = demo_catalog.load()
    result = catalog.audit(data["products"], data["categories"])
    codes = _codes(result)
    ids = lambda code: {item["id"] for item in codes[code]["items"]}  # noqa: E731
    assert "P-1002" in ids("meta_missing")
    assert "P-1002" in ids("title_all_caps")
    assert "P-1002" in ids("slug_turkish_chars")
    assert ids("duplicate_title") == {"P-1003", "P-1004"}
    assert ids("duplicate_meta") == {"P-1003", "P-1004"}
    assert "P-1003" in ids("image_missing")
    assert "P-1003" in ids("slug_quality")
    assert "P-1005" in ids("seo_title_long")
    assert "P-1005" in ids("description_missing")
    assert "P-1002" in ids("out_of_stock_indexed")
    assert ids("category_meta_missing") == {"C-2", "C-3"}
    assert "P-1001" not in {item["id"] for issue in result["issues"] for item in issue["items"] if issue["severity"] != "info"}
    summary = result["summary"]
    assert summary["products"] == 5 and summary["categories"] == 3
    assert 0 <= summary["score"] < 100
    severities = [issue["severity"] for issue in result["issues"]]
    assert severities == sorted(severities, key=["critical", "warning", "info"].index)


def test_audit_ignores_inactive_and_handles_empty_catalog():
    assert catalog.audit([], [])["summary"]["score"] is None
    passive = catalog.product(id=1, name="PASİF ÜRÜN ADI BURADA", active="0")
    assert catalog.audit([passive])["issues"] == []


def test_turkish_text_helpers():
    assert catalog.tr_lower("IŞIK İPEK") == "ışık ipek"
    assert catalog.slugify("Çocuk Ayakkabısı & Şık Ürün") == "cocuk-ayakkabisi-sik-urun"
    assert catalog.plain_text("<p>Merhaba&nbsp;<b>dünya</b><script>x()</script></p>") == "Merhaba dünya"


def test_product_normalizer_strips_html_and_bounds_values():
    item = catalog.product(id=7, name="<b>Ad</b>", images=["a", "b"], stock=True, price="12", attributes={"Renk": "<i>Mavi</i>"})
    assert item["name"] == "Ad" and item["imageCount"] == 2
    assert item["stock"] is None and item["price"] is None
    assert item["attributes"] == {"Renk": "Mavi"}


# --- IdeaSoft -----------------------------------------------------------------

def _response(body):
    return {"status": 200, "headers": {}, "body": body if isinstance(body, bytes) else json.dumps(body).encode()}


def test_ideasoft_maps_products_defensively():
    item = {"id": 12, "name": "Deri Çanta", "slug": "deri-canta", "pageTitle": "Deri Çanta | Marka", "metaDescription": "Açıklama",
            "detail": {"details": "<p>Uzun açıklama</p>"}, "brand": {"name": "Marka"}, "sku": "DC-1", "images": [{}, {}],
            "categories": [{"name": "Çanta"}], "status": 1, "stockAmount": 4, "price1": 499.9, "currency": {"abbr": "try"}}
    mapped = ideasoft.map_product(item, "https://magaza.example.test")
    assert mapped["url"] == "https://magaza.example.test/urun/deri-canta"
    assert mapped["description"] == "Uzun açıklama" and mapped["brand"] == "Marka"
    assert mapped["imageCount"] == 2 and mapped["categories"] == ["Çanta"]
    assert mapped["stock"] == 4 and mapped["price"] == 499.9 and mapped["currency"] == "TRY"
    sparse = ideasoft.map_product({"id": 1}, "https://magaza.example.test")
    assert sparse["name"] == "" and sparse["url"] == ""


def test_ideasoft_fetch_catalog_paginates_and_survives_category_failure(monkeypatch):
    calls = []

    def fake_request(url, method="GET", body=None, headers=None, **kwargs):
        calls.append(url)
        assert headers["Authorization"] == "Bearer erisim"
        if "/admin-api/products" in url:
            page = int(url.split("page=")[1].split("&")[0])
            count = ideasoft.PAGE_SIZE if page == 1 else 3
            return _response([{"id": f"{page}-{n}", "name": "Ürün", "slug": f"urun-{page}-{n}"} for n in range(count)])
        raise ideasoft.NetworkError("403")

    monkeypatch.setattr(ideasoft, "request", fake_request)
    result = ideasoft.fetch_catalog({"apiBaseUrl": "https://magaza.example.test", "storeUrl": "https://magaza.example.test"}, "erisim")
    assert len(result["products"]) == ideasoft.PAGE_SIZE + 3
    assert result["categories"] == [] and result["truncated"] is True
    assert sum("/admin-api/products" in url for url in calls) == 2


def test_ideasoft_token_response_must_contain_tokens(monkeypatch):
    monkeypatch.setattr(ideasoft, "request", lambda *a, **k: _response({"access_token": "a"}))
    with pytest.raises(ideasoft.NetworkError):
        ideasoft.refresh("https://magaza.example.test", "id", "sir", "yenile")
    monkeypatch.setattr(ideasoft, "request", lambda *a, **k: _response({"access_token": "a", "refresh_token": "b", "expires_in": 3600}))
    tokens = ideasoft.refresh("https://magaza.example.test", "id", "sir", "yenile")
    assert tokens["accessToken"] == "a" and tokens["refreshToken"] == "b" and tokens["expiresAt"] > time.time()


# --- Ticimax ------------------------------------------------------------------

TICIMAX_PRODUCTS = b"""<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><SelectUrunResponse xmlns="http://tempuri.org/">
<SelectUrunResult xmlns:a="http://schemas.datacontract.org/2004/07/"><a:UrunKarti><a:ID>55</a:ID><a:UrunAdi>Bambu Havlu</a:UrunAdi>
<a:SeoSayfaBaslik>Bambu Havlu Seti</a:SeoSayfaBaslik><a:SeoSayfaAciklama>Yumu\xc5\x9fak</a:SeoSayfaAciklama><a:Aciklama>&lt;p&gt;Metin&lt;/p&gt;</a:Aciklama>
<a:Marka>Ev</a:Marka><a:Resimler><a:string>1.jpg</a:string><a:string>2.jpg</a:string></a:Resimler>
<a:Kategoriler><a:string>Banyo</a:string></a:Kategoriler><a:Varyasyonlar><a:Varyasyon><a:StokAdedi>2</a:StokAdedi></a:Varyasyon>
<a:Varyasyon><a:StokAdedi>3</a:StokAdedi></a:Varyasyon></a:Varyasyonlar><a:UrunSayfaAdresi>/bambu-havlu</a:UrunSayfaAdresi><a:Aktif>true</a:Aktif></a:UrunKarti>
</SelectUrunResult></SelectUrunResponse></s:Body></s:Envelope>"""

TICIMAX_CATEGORIES = b"""<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><SelectKategoriResponse xmlns="http://tempuri.org/">
<SelectKategoriResult xmlns:a="http://schemas.datacontract.org/2004/07/"><a:Kategori><a:ID>3</a:ID><a:PID>0</a:PID><a:Tanim>Banyo</a:Tanim>
<a:Aktif>true</a:Aktif></a:Kategori></SelectKategoriResult></SelectKategoriResponse></s:Body></s:Envelope>"""


def test_ticimax_fetch_catalog_maps_soap(monkeypatch):
    seen = []

    def fake_request(url, method="GET", body=None, headers=None, **kwargs):
        seen.append((url, headers["SOAPAction"], body))
        return _response(TICIMAX_PRODUCTS if b"SelectUrun" in body else TICIMAX_CATEGORIES)

    monkeypatch.setattr(ticimax, "request", fake_request)
    result = ticimax.fetch_catalog({"apiBaseUrl": "https://magaza.example.test", "storeUrl": "https://magaza.example.test"}, "UYE<&>KOD")
    product = result["products"][0]
    assert product["id"] == "55" and product["name"] == "Bambu Havlu" and product["description"] == "Metin"
    assert product["imageCount"] == 2 and product["stock"] == 5 and product["categories"] == ["Banyo"]
    assert product["url"] == "https://magaza.example.test/bambu-havlu" and product["slug"] == "bambu-havlu"
    assert result["categories"][0]["name"] == "Banyo" and result["categories"][0]["parentId"] is None
    assert seen[0][0] == "https://magaza.example.test/Servis/UrunServis.svc"
    assert seen[0][1] == '"http://tempuri.org/IUrunServis/SelectUrun"'
    assert b"UYE&lt;&amp;&gt;KOD" in seen[0][2]


def test_ticimax_rejects_doctype_and_faults(monkeypatch):
    monkeypatch.setattr(ticimax, "request", lambda *a, **k: _response(b'<!DOCTYPE x [<!ENTITY a "b">]><x/>'))
    with pytest.raises(ticimax.NetworkError):
        ticimax.fetch_catalog({"apiBaseUrl": "https://m.example.test", "storeUrl": "https://m.example.test"}, "kod")
    fault = b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault><faultstring>x</faultstring></s:Fault></s:Body></s:Envelope>'
    monkeypatch.setattr(ticimax, "request", lambda *a, **k: _response(fault))
    with pytest.raises(ticimax.NetworkError):
        ticimax.fetch_catalog({"apiBaseUrl": "https://m.example.test", "storeUrl": "https://m.example.test"}, "kod")


# --- API ----------------------------------------------------------------------

def _site_id(auth_client):
    return auth_client.get("/api/sites").json()["sites"][0]["id"]


def test_commerce_requires_login(client):
    assert client.get("/api/sites/x/commerce").status_code == 401


def test_commerce_unknown_site_is_404(auth_client):
    assert auth_client.get("/api/sites/yok/commerce").status_code == 404
    assert auth_client.post("/api/sites/yok/commerce/sync", json={}, headers=HEADERS).status_code == 404


def test_example_sync_and_audit_flow(auth_client):
    site_id = _site_id(auth_client)
    before = auth_client.get(f"/api/sites/{site_id}/commerce").json()
    assert before["snapshot"] == {"synced": False} and before["exampleMode"] is True
    assert auth_client.get(f"/api/sites/{site_id}/commerce/audit").json()["synced"] is False
    synced = auth_client.post(f"/api/sites/{site_id}/commerce/sync", json={}, headers=HEADERS)
    assert synced.status_code == 200, synced.text
    assert synced.json()["products"] == 5 and synced.json()["source"] == "example"
    audit = auth_client.get(f"/api/sites/{site_id}/commerce/audit").json()
    assert audit["synced"] is True and audit["summary"]["products"] == 5 and audit["issues"]
    found = auth_client.get(f"/api/sites/{site_id}/commerce/products", params={"q": "HAVLU"}).json()["products"]
    assert all("havlu" in catalog.tr_lower(item["name"]) for item in found)


def test_connection_secrets_are_encrypted_and_never_returned(auth_client, data_dir):
    site_id = _site_id(auth_client)
    secret = "TicimaxUyeKodu-ABC123XYZ"
    saved = auth_client.put(f"/api/sites/{site_id}/commerce/connection", json={"platform": "ticimax", "memberCode": secret}, headers=HEADERS)
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["configured"] is True and body["credentials"] == {"memberCode": True}
    assert body["apiBaseUrl"] == "https://store.example.test"
    assert secret not in saved.text and secret not in auth_client.get(f"/api/sites/{site_id}/commerce").text
    raw = (data_dir / "seo.db").read_bytes() if (data_dir / "seo.db").exists() else b"".join(p.read_bytes() for p in data_dir.glob("*.db*"))
    assert secret.encode() not in raw
    # Sırrı göndermeden güncellemek eski sırrı korur.
    again = auth_client.put(f"/api/sites/{site_id}/commerce/connection", json={"platform": "ticimax"}, headers=HEADERS).json()
    assert again["configured"] is True
    removed = auth_client.delete(f"/api/sites/{site_id}/commerce/connection", headers=HEADERS)
    assert removed.status_code == 200
    assert auth_client.get(f"/api/sites/{site_id}/commerce").json()["connection"] == {"platform": None, "configured": False}


def test_connection_validation(auth_client):
    site_id = _site_id(auth_client)
    url = f"/api/sites/{site_id}/commerce/connection"
    bad = [
        {"platform": "shopify"},
        {"platform": "ticimax", "apiBaseUrl": "https://baska.example.test"},
        {"platform": "ticimax", "apiBaseUrl": "https://store.example.test/api"},
        {"platform": "ticimax", "apiBaseUrl": "http://store.example.test"},
        {"platform": "ticimax", "memberCode": "kod boşluklu"},
        {"platform": "ticimax", "extra": 1},
        {"platform": "ideasoft", "productUrlPattern": "urun"},
    ]
    for payload in bad:
        response = auth_client.put(url, json=payload, headers=HEADERS)
        assert response.status_code == 400, (payload, response.text)


def test_ideasoft_oauth_state_is_single_use(auth_client, monkeypatch):
    site_id = _site_id(auth_client)
    auth_client.put(f"/api/sites/{site_id}/commerce/connection",
                    json={"platform": "ideasoft", "clientId": "istemci-123", "clientSecret": "gizli-sir-456"}, headers=HEADERS)
    # Örnek kipte dış yetkilendirme kapalıdır; durumu doğrudan katmandan başlatıyoruz.
    assert auth_client.post(f"/api/sites/{site_id}/commerce/ideasoft/authorize", json={}, headers=HEADERS).status_code == 409
    started = store.start_ideasoft_authorization(site_id)
    assert started["redirectUri"] == "http://127.0.0.1:18614/public/commerce/ideasoft/callback"
    assert "client_id=istemci-123" in started["authorizeUrl"] and "gizli" not in started["authorizeUrl"]
    state = started["authorizeUrl"].split("state=")[1].split("&")[0]
    monkeypatch.setattr(ideasoft, "exchange_code", lambda *a: {"accessToken": "erisim-1", "refreshToken": "yenileme-1", "expiresAt": time.time() + 3600})
    ok = auth_client.get("/public/commerce/ideasoft/callback", params={"state": state, "code": "kod"}, follow_redirects=False)
    assert ok.status_code == 303
    status = auth_client.get(f"/api/sites/{site_id}/commerce").json()["connection"]
    assert status["authorized"] is True and status["configured"] is True
    assert "erisim-1" not in json.dumps(status) and "yenileme-1" not in json.dumps(status)
    replay = auth_client.get("/public/commerce/ideasoft/callback", params={"state": state, "code": "kod"}, follow_redirects=False)
    assert replay.status_code == 400
    forged = auth_client.get("/public/commerce/ideasoft/callback", params={"state": "x" * 40, "code": "kod"}, follow_redirects=False)
    assert forged.status_code == 400 and "<script" not in forged.text


def test_ideasoft_refresh_rotates_stored_token(auth_client, monkeypatch):
    site_id = _site_id(auth_client)
    auth_client.put(f"/api/sites/{site_id}/commerce/connection",
                    json={"platform": "ideasoft", "clientId": "istemci-123", "clientSecret": "gizli-sir-456"}, headers=HEADERS)
    store._store_tokens(site_id, {"accessToken": "eski", "refreshToken": "yenileme-eski", "expiresAt": time.time() - 10})
    used = []
    monkeypatch.setattr(ideasoft, "refresh", lambda base, cid, secret, token: used.append((cid, secret, token)) or
                        {"accessToken": "yeni", "refreshToken": "yenileme-yeni", "expiresAt": time.time() + 3600})
    from backend.db import db
    with db() as con:
        row = store._row(con, site_id)
    assert store._ideasoft_token(site_id, row) == "yeni"
    assert used == [("istemci-123", "gizli-sir-456", "yenileme-eski")]
    with db() as con:
        row = store._row(con, site_id)
    assert store._secret(row, "refreshToken") == "yenileme-yeni"
    assert store._ideasoft_token(site_id, row) == "yeni" and len(used) == 1


def test_score_is_average_record_health():
    data = demo_catalog.load()
    good = [item for item in data["products"] if item["id"] == "P-1001"]
    assert catalog.audit(good, [])["summary"]["score"] == 100
    # Tek bir çok sorunlu ürün, sağlıklı ürünlerle birlikteyken kataloğu sıfırlamaz.
    bad = catalog.product(id="X", name="KÖTÜ ÜRÜN ADI BURADA", stock=0)
    assert catalog.audit(good + [bad], [])["summary"]["score"] == 50
