"""Parola özeti, oturum belirteci ve kayıt şifreleme yardımcıları."""
import pytest
from cryptography.fernet import Fernet, InvalidToken

from backend import security


def test_password_hash_is_salted_and_verifiable():
    first = security.password_hash("çok-gizli-parola-123")
    second = security.password_hash("çok-gizli-parola-123")
    assert first != second, "Aynı parola farklı tuzla özetlenmeli"
    assert first.startswith("scrypt$")
    assert security.verify_password("çok-gizli-parola-123", first)
    assert not security.verify_password("yanlış-parola", first)


@pytest.mark.parametrize("stored", ["", "scrypt$bozuk", "scrypt$$", "md5$abc$def", None])
def test_verify_password_rejects_malformed_hashes(stored):
    assert security.verify_password("herhangi", stored) is False


def test_token_hash_is_stable_and_not_reversible():
    token = "örnek-belirteç"
    assert security.token_hash(token) == security.token_hash(token)
    assert token not in security.token_hash(token)
    assert len(security.token_hash(token)) == 64


def test_encrypt_round_trip_with_external_master_key(monkeypatch):
    monkeypatch.setenv("SEO_MASTER_KEY", Fernet.generate_key().decode())
    encrypted = security.encrypt("api-anahtarı")
    assert encrypted and "api-anahtarı" not in encrypted
    assert security.decrypt(encrypted) == "api-anahtarı"
    assert security.encrypt("") == "" and security.decrypt("") == ""


def test_decrypt_fails_with_rotated_key(monkeypatch):
    monkeypatch.setenv("SEO_MASTER_KEY", Fernet.generate_key().decode())
    encrypted = security.encrypt("değer")
    monkeypatch.setenv("SEO_MASTER_KEY", Fernet.generate_key().decode())
    with pytest.raises(InvalidToken):
        security.decrypt(encrypted)


def test_production_requires_external_master_key(monkeypatch, data_dir):
    monkeypatch.delenv("SEO_MASTER_KEY", raising=False)
    monkeypatch.setenv("SEO_COOKIE_SECURE", "1")
    with pytest.raises(RuntimeError, match="SEO_MASTER_KEY"):
        security.cipher()
    assert not (data_dir / ".master-key").exists()


def test_local_master_key_is_created_once_with_private_mode(monkeypatch, data_dir):
    monkeypatch.delenv("SEO_MASTER_KEY", raising=False)
    monkeypatch.setenv("SEO_COOKIE_SECURE", "0")
    encrypted = security.encrypt("yerel")
    key_file = data_dir / ".master-key"
    assert key_file.exists()
    assert key_file.stat().st_mode & 0o077 == 0
    assert security.decrypt(encrypted) == "yerel"
