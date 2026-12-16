"""Site ve içerik kayıtlarının doğrulama ve yaşam döngüsü kuralları."""
from conftest import HEADERS

SITE = {"name": "Test Mağaza", "url": "https://magaza.example.test", "platform": "custom", "keywords": "ayakkabı, spor ayakkabı, ayakkabı"}


def test_create_site_normalizes_fields(auth_client):
    response = auth_client.post("/api/sites", json={**SITE, "url": "https://magaza.example.test/"}, headers=HEADERS)
    assert response.status_code == 201, response.text
    site = response.json()
    assert site["url"] == "https://magaza.example.test"
    assert site["keywords"] == ["ayakkabı", "spor ayakkabı"]
    assert site["timezone"] == "Europe/Istanbul"
    assert auth_client.get(f"/api/sites/{site['id']}").json()["name"] == "Test Mağaza"


def test_create_site_rejects_invalid_values(auth_client):
    cases = [
        {"url": "http://localhost"},
        {"platform": "joomla"},
        {"connectionType": "ftp"},
        {"dailyLimit": 50},
        {"runHours": [9, 9]},
        {"timezone": "Mars/Olympus"},
        {"secret": "kisa"},
        {"connectorUrl": "https://baska.example.test/connector.php"},
    ]
    for overrides in cases:
        response = auth_client.post("/api/sites", json={**SITE, **overrides}, headers=HEADERS)
        assert response.status_code == 400, (overrides, response.text)


def test_site_secrets_are_never_returned(auth_client):
    secret = "s" * 40
    site = auth_client.post("/api/sites", json={**SITE, "connectorUrl": "https://magaza.example.test/connector.php", "connectionType": "connector", "secret": secret}, headers=HEADERS).json()
    listing = auth_client.get("/api/sites").text
    detail = auth_client.get(f"/api/sites/{site['id']}").text
    assert secret not in listing and secret not in detail
    assert "_secrets" not in listing and "_secrets" not in detail


def test_delete_site_removes_its_contents(auth_client):
    site = auth_client.post("/api/sites", json=SITE, headers=HEADERS).json()
    assert auth_client.delete(f"/api/sites/{site['id']}", headers=HEADERS).status_code == 200
    assert auth_client.get(f"/api/sites/{site['id']}").status_code == 404
    assert all(item["siteId"] != site["id"] for item in auth_client.get("/api/contents").json()["contents"])


def test_content_cannot_move_between_sites(auth_client):
    other = auth_client.post("/api/sites", json=SITE, headers=HEADERS).json()
    response = auth_client.patch("/api/contents/demo-article", json={"siteId": other["id"]}, headers=HEADERS)
    assert response.status_code == 400


def test_schedule_requires_future_time_with_timezone(auth_client):
    for value in ("2020-01-01T09:00:00+03:00", "2099-01-01T09:00:00", "yarın"):
        response = auth_client.post("/api/contents/demo-article/schedule", json={"scheduledAt": value}, headers=HEADERS)
        assert response.status_code == 400, value


def test_content_filters(auth_client):
    assert len(auth_client.get("/api/contents?siteId=demo-store").json()["contents"]) == 1
    assert auth_client.get("/api/contents?siteId=yok").json()["contents"] == []
    assert auth_client.get("/api/contents?status=published").json()["contents"] == []


def test_unknown_routes_do_not_leak_errors(auth_client):
    response = auth_client.get("/api/sites/olmayan-site")
    assert response.status_code == 404
