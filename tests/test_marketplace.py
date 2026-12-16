"""Pazaryeri başlık/açıklama kuralları, öneri üretimi ve API uçları."""
import pytest

from conftest import HEADERS
from backend.commerce import catalog, marketplace


def _codes(result):
    return {issue["code"] for issue in result["issues"]}


def test_validate_flags_forbidden_content():
    result = marketplace.validate("trendyol", "SÜPER İNDİRİM!!! ⭐ Termos Termos Termos www.ornek.com",
                                  "Bizi 0532 123 45 67 numarasından arayın veya bilgi@ornek.com adresine yazın. X markasının muadili.")
    assert {"title_promo", "title_symbols", "title_contact", "title_repeated", "title_caps", "description_contact", "comparison"} <= _codes(result)
    assert result["ready"] is False and result["score"] == 0


def test_validate_accepts_clean_listing_and_respects_abbreviations():
    title = "Örnek Marka Paslanmaz Çelik Termos 500 ml LED Göstergeli Siyah"
    description = "Çift cidarlı paslanmaz çelik gövde içeceği 12 saat sıcak, 24 saat soğuk tutar. " * 3
    result = marketplace.validate("trendyol", title, description, "Örnek Marka")
    assert result["ready"] is True
    assert "title_caps" not in _codes(result) and "title_brand_first" not in _codes(result)


@pytest.mark.parametrize("market,length,code", [("amazon_tr", 76, "title_long"), ("amazon_tr", 75, None),
                                                ("trendyol", 101, "title_long"), ("hepsiburada", 29, "title_short")])
def test_title_length_limits(market, length, code):
    title = ("Kelime " * 40)[:length].rstrip()
    title = title + "x" * (length - len(title))
    result = marketplace.validate(market, title, "a" * 300)
    errors = {issue["code"] for issue in result["issues"] if issue["severity"] == "error"}
    assert (code in errors) if code else not (errors & {"title_long", "title_short"})


def test_promo_words_match_whole_words_only():
    assert "title_promo" not in _codes(marketplace.validate("n11", "Kampanyolo Model Bisiklet Selesi Deri Kaplama Siyah", "a" * 200))
    assert "title_promo" in _codes(marketplace.validate("n11", "Bisiklet Selesi Ücretsiz Kargo Deri Kaplama Siyah", "a" * 200))


def test_suggest_cleans_and_fits_limit():
    product = catalog.product(id="1", name="SÜPER İNDİRİM ⭐ ÇELİK TERMOS TERMOS", brand="Örnek Marka",
                              description="Harika termos. Sipariş için bilgi@ornek.com veya 0532 123 45 67. Ücretsiz kargo!",
                              attributes={"Renk": "Siyah", "Hacim": "500 ml", "Garanti": "2 yıl"}, sku="TRM-1")
    draft = marketplace.suggest(product, "amazon_tr")
    assert draft["title"].startswith("Örnek Marka")
    assert "İndirim" not in draft["title"] and "⭐" not in draft["title"] and draft["title"].count("Termos") == 1
    assert "Siyah" in draft["title"] and len(draft["title"]) <= 75
    assert "@" not in draft["description"] and "0532" not in draft["description"]
    assert "ücretsiz kargo" not in catalog.tr_lower(draft["description"])
    assert "- Renk: Siyah" in draft["description"] and "Garanti" not in draft["description"]
    validation = marketplace.validate("amazon_tr", draft["title"], draft["description"], "Örnek Marka")
    assert not {"title_promo", "title_symbols", "description_contact"} & _codes(validation)


def test_overrides_are_validated():
    assert marketplace.clean_overrides({"amazon_tr": {"titleMax": 200, "titleIdealMax": 150}}) == {"amazon_tr": {"titleMax": 200, "titleIdealMax": 150}}
    for bad in [{"etsy": {}}, {"n11": {"titleMax": "100"}}, {"n11": {"foo": 1}}, {"n11": {"titleMax": 10}}, []]:
        with pytest.raises(marketplace.MarketplaceError):
            marketplace.clean_overrides(bad)


def _site_id(auth_client):
    return auth_client.get("/api/sites").json()["sites"][0]["id"]


def test_marketplace_api_flow(auth_client):
    site_id = _site_id(auth_client)
    base = f"/api/sites/{site_id}/commerce"
    assert auth_client.post(base + "/marketplace/preview", json={"productId": "P-1002"}, headers=HEADERS).status_code == 404
    auth_client.post(base + "/sync", json={}, headers=HEADERS)
    preview = auth_client.post(base + "/marketplace/preview", json={"productId": "P-1002", "marketplaces": ["trendyol", "amazon_tr"]}, headers=HEADERS)
    assert preview.status_code == 200, preview.text
    results = preview.json()["results"]
    assert [item["marketplace"] for item in results] == ["trendyol", "amazon_tr"]
    assert "title_caps" in {issue["code"] for issue in results[0]["current"]["issues"]}
    assert "title_caps" not in {issue["code"] for issue in results[0]["suggestion"]["validation"]["issues"]}

    saved = auth_client.put(base + "/marketplace/rules", json={"amazon_tr": {"titleMax": 200, "titleIdealMax": 150}}, headers=HEADERS)
    assert saved.status_code == 200, saved.text
    assert saved.json()["profiles"]["amazon_tr"]["titleMax"] == 200 and saved.json()["profiles"]["amazon_tr"]["customized"] is True
    long_title = "Örnek Marka " + "Uzun Ürün Başlığı " * 6
    checked = auth_client.post(base + "/marketplace/validate", json={"marketplace": "amazon_tr", "title": long_title, "description": "a" * 300}, headers=HEADERS)
    assert "title_long" not in _codes(checked.json())
    reset = auth_client.put(base + "/marketplace/rules", json={}, headers=HEADERS).json()
    assert reset["profiles"]["amazon_tr"]["titleMax"] == 75 and reset["profiles"]["amazon_tr"]["customized"] is False
    assert auth_client.put(base + "/marketplace/rules", json={"amazon_tr": {"titleMax": 5}}, headers=HEADERS).status_code == 400
    assert auth_client.post(base + "/marketplace/validate", json={"marketplace": "ebay", "title": "x"}, headers=HEADERS).status_code == 400
