"""Beyaz etiketli aylık müşteri raporu: marka ayarları, ay sınırları ve güvenli HTML."""
import json
from datetime import datetime, timedelta, timezone

from conftest import HEADERS
from backend import client_report, google_integration, search_console
from backend.db import db, dump


def _site_id(auth_client):
    return auth_client.get("/api/sites").json()["sites"][0]["id"]


def _last_month():
    first = datetime.now(timezone.utc).date().replace(day=1)
    return (first - timedelta(days=1)).replace(day=1)


def test_branding_is_validated_and_saved(auth_client):
    assert auth_client.get("/api/reports/branding").json()["agencyName"] == "EZAR.TR"
    bad = [{"primaryColor": "red"}, {"logoUrl": "http://logo.example.test/a.png"}, {"logoUrl": "javascript:alert(1)"},
           {"contactEmail": "gecersiz"}, {"agencyName": ""}, {"unknown": "x"}, {"agencyName": "a" * 81}]
    for payload in bad:
        assert auth_client.put("/api/reports/branding", json=payload, headers=HEADERS).status_code == 400, payload
    saved = auth_client.put("/api/reports/branding", json={"agencyName": "Ajans Örnek", "primaryColor": "#0F7A4A",
                                                             "logoUrl": "https://cdn.example.test/logo.png", "contactEmail": "rapor@ajans.example.test"}, headers=HEADERS)
    assert saved.status_code == 200, saved.text
    assert saved.json()["agencyName"] == "Ajans Örnek" and saved.json()["footerNote"]


def test_month_validation(auth_client):
    site_id = _site_id(auth_client)
    for value in ("2026-13", "26-01", "2026/01", "2999-01"):
        assert auth_client.get(f"/api/sites/{site_id}/reports/monthly", params={"month": value}).status_code == 400, value
    assert auth_client.get("/api/sites/yok/reports/monthly").status_code == 404
    default = auth_client.get(f"/api/sites/{site_id}/reports/monthly").json()
    assert default["month"] == _last_month().strftime("%Y-%m")


def test_report_counts_only_selected_month(auth_client):
    site_id = _site_id(auth_client)
    month = _last_month()
    inside = datetime(month.year, month.month, 15, 10, tzinfo=timezone.utc).isoformat()
    outside = datetime(month.year, month.month, 1, tzinfo=timezone.utc).replace(day=1) - timedelta(days=3)
    with db() as con:
        for ident, stamp in (("r-in", inside), ("r-out", outside.isoformat())):
            con.execute("INSERT INTO contents(id,site_id,status,type,data,body_hash,created_at,updated_at,published_at,published_url) VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (ident, site_id, "published", "blog", dump({"title": f"Yazı {ident} <script>"}), "h", stamp, stamp, stamp, f"https://store.example.test/{ident}"))
    search_console.init_schema()
    google_integration.init_schema()
    with db() as con:
        con.execute("INSERT INTO google_sc_snapshots(site_id,binding,data,synced_at) VALUES(?,?,?,?)",
                    (site_id, google_integration.binding(site_id), dump({"rows": _sc_rows(month)}), inside))
    report = auth_client.get(f"/api/sites/{site_id}/reports/monthly", params={"month": month.strftime("%Y-%m")}).json()
    assert [item["title"] for item in report["content"]["published"]] == ["Yazı r-in <script>"]
    assert report["content"]["publishedCount"] == 1 and "1 yeni içerik yayımlandı." in report["highlights"]
    search = report["searchConsole"]
    assert search["available"] is True
    assert search["current"]["clicks"] == 30 and search["previous"]["clicks"] == 20
    assert search["current"]["topQueries"][0] == {"name": "termos", "clicks": 30, "impressions": 300}
    assert "Organik tıklamalar önceki aya göre %50 arttı." in report["highlights"]


def _sc_rows(month):
    previous = (month - timedelta(days=1)).replace(day=1)
    return [{"dimensions": {"date": month.replace(day=2).isoformat(), "query": "termos", "page": "https://store.example.test/a"}, "clicks": 30, "impressions": 300, "ctr": .1, "position": 4},
            {"dimensions": {"date": previous.replace(day=2).isoformat(), "query": "termos", "page": "https://store.example.test/a"}, "clicks": 20, "impressions": 250, "ctr": .08, "position": 6}]


def test_html_report_escapes_everything_and_uses_branding(auth_client):
    site_id = _site_id(auth_client)
    auth_client.put("/api/reports/branding", json={"agencyName": "Ajans <b>Kalın</b>", "primaryColor": "#123456", "footerNote": "\"><script>alert(1)</script>"}, headers=HEADERS)
    auth_client.put(f"/api/sites/{site_id}/reports/settings", json={"clientName": "Müşteri <img src=x onerror=alert(1)>", "monthNote": "Satır 1\nSatır 2"}, headers=HEADERS)
    response = auth_client.get(f"/api/sites/{site_id}/reports/monthly.html")
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
    html = response.text
    assert "<script" not in html and "onerror=alert" not in html.replace("onerror=alert(1)&gt;", "")
    assert "Müşteri &lt;img src=x onerror=alert(1)&gt;" in html and "Ajans &lt;b&gt;Kalın&lt;/b&gt;" in html
    assert "--brand:#123456" in html and "Satır 1<br>Satır 2" in html
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


def test_report_requires_login(client):
    assert client.get("/api/reports/branding").status_code == 401
    assert client.get("/api/sites/demo-store/reports/monthly.html").status_code == 401


def test_render_handles_missing_sections():
    sample = {"branding": {**client_report.DEFAULT_BRANDING, "primaryColor": "kötü"}, "searchConsole": {"available": False}, "highlights": [], "monthNote": "",
              "content": {"published": [], "publishedCount": 0, "created": 0, "approved": 0, "scheduledNext": 0}, "inventory": {key: 0 for key in client_report.EVENT_NAMES},
              "runs": {"completed": 0}, "commerce": None, "activities": [], "clientName": "", "siteName": "Site", "monthLabel": "Ocak 2026",
              "siteUrl": "https://s.example.test", "timezone": "Europe/Istanbul", "limitations": []}
    html = client_report.render_html(sample)
    assert "--brand:#2556d8" in html and "Search Console verisi bulunmuyor" in html
    json.dumps(sample)


def test_stale_search_console_snapshot_is_ignored(auth_client):
    site_id = _site_id(auth_client)
    month = _last_month()
    search_console.init_schema()
    with db() as con:
        con.execute("INSERT INTO google_sc_snapshots(site_id,binding,data,synced_at) VALUES(?,?,?,?)", (site_id, "eski-mulk", dump({"rows": _sc_rows(month)}), "x"))
    report = auth_client.get(f"/api/sites/{site_id}/reports/monthly", params={"month": month.strftime("%Y-%m")}).json()
    assert report["searchConsole"] == {"available": False, "stale": True}
