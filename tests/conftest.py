"""Ortak test kurulumu: her test kendi geçici veri klasörüyle, ağ kapalı çalışır."""
import os

os.environ["SEO_EXAMPLE_MODE"] = "1"
os.environ["SEO_DISABLE_WORKER"] = "1"
os.environ["SEO_COOKIE_SECURE"] = "0"
os.environ["SEO_ORIGIN"] = "http://127.0.0.1:18614"

import pytest
from fastapi.testclient import TestClient

ORIGIN = "http://127.0.0.1:18614"
HEADERS = {"Origin": ORIGIN}
DEMO_USER = {"username": "ezar", "password": "ezar-demo-password-2026"}


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Veritabanı ve yerel şifreleme anahtarını testlere özel klasöre yönlendirir."""
    from backend import db as storage
    import backend.security
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path)
    monkeypatch.setattr(backend.security, "DATA_DIR", tmp_path)
    monkeypatch.delenv("SEO_MASTER_KEY", raising=False)
    return tmp_path


@pytest.fixture
def client(data_dir):
    from backend.app import app
    with TestClient(app, base_url=ORIGIN) as test_client:
        yield test_client


@pytest.fixture
def auth_client(client):
    response = client.post("/api/auth/login", json=DEMO_USER, headers=HEADERS)
    assert response.status_code == 200, response.text
    return client
