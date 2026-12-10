"""Örneğin dış servisleri kapattığını ve yerel giriş/taslak akışını doğrular."""
import os
os.environ["SEO_EXAMPLE_MODE"] = "1"
os.environ["SEO_DISABLE_WORKER"] = "1"
os.environ["SEO_COOKIE_SECURE"] = "0"
os.environ["SEO_ORIGIN"] = "http://127.0.0.1:18614"
from fastapi.testclient import TestClient
from backend import db as storage
from backend.app import app
from backend.network import NetworkError, request, validate_url
import pytest


def test_network_is_disabled_before_dns(monkeypatch):
    def unexpected_dns(*args, **kwargs):
        raise AssertionError("Örnek dış DNS çağrısı yapmamalı")
    monkeypatch.setattr("backend.network.socket.getaddrinfo", unexpected_dns)
    with pytest.raises(NetworkError, match="dış servis"):
        request("https://example.com")
    assert validate_url("https://store.example.test")[0].hostname == "store.example.test"


def test_local_demo_login_and_content(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    import backend.security
    monkeypatch.setattr(backend.security, "DATA_DIR", tmp_path)
    with TestClient(app, base_url="http://127.0.0.1:18614") as client:
        headers={"Origin":"http://127.0.0.1:18614"}
        assert client.get("/api/overview").status_code == 401
        response=client.post("/api/auth/login", json={"username":"ezar","password":"ezar-demo-password-2026"},headers=headers)
        assert response.status_code == 200
        overview=client.get("/api/overview")
        assert overview.status_code == 200
        assert overview.json()["stats"]["sites"] == 1
        assert overview.json()["sites"][0]["url"] == "https://store.example.test"
        content=client.get("/api/contents").json()["contents"][0]
        assert content["id"] == "demo-article"
        assert client.post("/api/contents/demo-article/publish",json={},headers=headers).status_code == 409
        assert client.post("/api/sites/demo-store/run",json={},headers=headers).status_code == 409
