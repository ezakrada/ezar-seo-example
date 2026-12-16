"""Ağ katmanı: SSRF korumaları ve örnek kipte dış bağlantı yasağı."""
import pytest

from backend import network
from backend.network import NetworkError, validate_url


@pytest.mark.parametrize("url", [
    "ftp://store.example.test/",
    "javascript:alert(1)",
    "https://user:pass@store.example.test/",
    "https://store.example.test:8443/",
    "https://localhost/",
    "https://servis.local/",
    "https://metadata.google.internal/",
    "https://store.example.test/ boşluk",
    "https://store.example.test/\x00",
    "https://",
    "",
    None,
    123,
])
def test_validate_url_rejects_unsafe_addresses(url):
    with pytest.raises(NetworkError):
        validate_url(url)


def test_validate_url_requires_https_when_asked():
    with pytest.raises(NetworkError):
        validate_url("http://store.example.test/", require_https=True)
    parsed, addresses = validate_url("https://store.example.test/", require_https=True)
    assert parsed.hostname == "store.example.test"
    assert addresses == ["192.0.2.1"]


def test_example_mode_allows_only_example_test_hosts():
    with pytest.raises(NetworkError, match="example.test"):
        validate_url("https://www.ezar.tr/")


def test_live_mode_blocks_private_ip_resolution(monkeypatch):
    monkeypatch.setenv("SEO_EXAMPLE_MODE", "0")
    for private in ("127.0.0.1", "10.0.0.5", "192.168.1.10", "169.254.169.254", "::1"):
        monkeypatch.setattr(network.socket, "getaddrinfo", lambda *a, _ip=private, **k: [(None, None, None, None, (_ip, 443))])
        with pytest.raises(NetworkError, match="IP"):
            validate_url("https://magaza.com.tr/")


def test_live_mode_accepts_public_ip(monkeypatch):
    monkeypatch.setenv("SEO_EXAMPLE_MODE", "0")
    monkeypatch.setattr(network.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, ("93.184.216.34", 443))])
    parsed, addresses = validate_url("https://magaza.com.tr/urunler")
    assert addresses == ["93.184.216.34"]


def test_live_mode_rejects_mixed_public_and_private_answers(monkeypatch):
    monkeypatch.setenv("SEO_EXAMPLE_MODE", "0")
    answers = [(None, None, None, None, ("93.184.216.34", 443)), (None, None, None, None, ("10.0.0.1", 443))]
    monkeypatch.setattr(network.socket, "getaddrinfo", lambda *a, **k: answers)
    with pytest.raises(NetworkError):
        validate_url("https://magaza.com.tr/")


def test_dns_failure_is_reported_as_network_error(monkeypatch):
    monkeypatch.setenv("SEO_EXAMPLE_MODE", "0")
    def fail(*args, **kwargs):
        raise OSError("dns")
    monkeypatch.setattr(network.socket, "getaddrinfo", fail)
    with pytest.raises(NetworkError, match="çözümlenemedi"):
        validate_url("https://olmayan-alan-adi.com.tr/")


def test_json_request_is_blocked_in_example_mode():
    with pytest.raises(NetworkError, match="dış servis"):
        network.json_request("https://store.example.test/api", {"a": 1})
