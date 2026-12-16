"""Güvenilir vekil arkasında istemci adresi ve ilgili sınırlar."""
from types import SimpleNamespace

import pytest

from backend import client_ip
from conftest import DEMO_USER, HEADERS


def fake_request(peer, forwarded=None):
    headers = {"x-forwarded-for": forwarded} if forwarded is not None else {}
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


def test_without_trusted_proxies_forwarded_header_is_ignored(monkeypatch):
    monkeypatch.delenv("SEO_TRUSTED_PROXIES", raising=False)
    assert client_ip.client_address(fake_request("203.0.113.9", "198.51.100.1")) == "203.0.113.9"


def test_trusted_proxy_uses_rightmost_untrusted_hop(monkeypatch):
    monkeypatch.setenv("SEO_TRUSTED_PROXIES", "127.0.0.1, 10.0.0.0/8")
    request = fake_request("127.0.0.1", "1.2.3.4, 198.51.100.7, 10.1.2.3")
    assert client_ip.client_address(request) == "198.51.100.7"


def test_untrusted_peer_cannot_spoof_forwarded_for(monkeypatch):
    monkeypatch.setenv("SEO_TRUSTED_PROXIES", "127.0.0.1")
    assert client_ip.client_address(fake_request("203.0.113.9", "1.1.1.1")) == "203.0.113.9"


def test_malformed_forwarded_chain_falls_back_to_proxy(monkeypatch):
    monkeypatch.setenv("SEO_TRUSTED_PROXIES", "127.0.0.1")
    assert client_ip.client_address(fake_request("127.0.0.1", "kotu-deger")) == "127.0.0.1"


def test_invalid_trusted_proxy_setting_is_reported(monkeypatch):
    monkeypatch.setenv("SEO_TRUSTED_PROXIES", "bu-bir-ip-degil")
    with pytest.raises(RuntimeError, match="SEO_TRUSTED_PROXIES"):
        client_ip.trusted_networks()


def test_login_limit_is_per_client_behind_proxy(client, monkeypatch):
    # TestClient bağlantıları "testclient" adresinden gelir; vekil olarak güvenilir sayılır.
    monkeypatch.setattr(client_ip, "_trusted", lambda address, networks: address in ("testclient", "10.0.0.1"))
    monkeypatch.setenv("SEO_TRUSTED_PROXIES", "10.0.0.1")
    attacker = {**HEADERS, "X-Forwarded-For": "198.51.100.66"}
    for _ in range(8):
        client.post("/api/auth/login", json={**DEMO_USER, "password": "yanlis"}, headers=attacker)
    assert client.post("/api/auth/login", json=DEMO_USER, headers=attacker).status_code == 429
    owner = {**HEADERS, "X-Forwarded-For": "203.0.113.5"}
    assert client.post("/api/auth/login", json=DEMO_USER, headers=owner).status_code == 200


def test_collector_limits_each_client_separately(client, monkeypatch):
    from backend import performance
    from backend.db import db
    url = "https://store.example.test/blog/demo-urun-secimi"
    with db() as con:
        con.execute("UPDATE contents SET status='published',published_url=?,published_at=updated_at WHERE id='demo-article'", (url,))
    key = performance.ensure_tracking_key("demo-store")
    monkeypatch.setattr(performance, "MAX_EVENTS_PER_CLIENT_PER_MINUTE", 3)

    def send(number, client_address):
        payload = {"url": url, "token": performance.tracking_token(key, "demo-store", url), "sessionId": f"oturum-{number:018d}", "event": "view", "trackerVersion": 1}
        return performance.collect("demo-store", payload, origin="https://store.example.test", user_agent="Mozilla/5.0 (Windows NT 10.0)", client=client_address)

    states = [send(n, "198.51.100.66")["state"] for n in range(4)]
    assert states[-1] == "rate_limited"
    assert states[:3] == ["recorded"] * 3, states
    assert send(10, "203.0.113.5")["state"] == "recorded"
