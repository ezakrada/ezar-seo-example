"""Kimlik doğrulama, oturum ve güvenlik ara katmanı."""
from conftest import DEMO_USER, HEADERS


def test_health_is_public(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_security_headers_are_set(client):
    response = client.get("/api/health")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert "noindex" in response.headers["X-Robots-Tag"]


def test_protected_routes_require_session(client):
    for path in ("/api/overview", "/api/sites", "/api/contents", "/api/auth/me", "/downloads/x.zip"):
        assert client.get(path).status_code == 401, path


def test_wrong_password_is_rejected_without_user_enumeration(client):
    wrong_password = client.post("/api/auth/login", json={**DEMO_USER, "password": "yanlis"}, headers=HEADERS)
    unknown_user = client.post("/api/auth/login", json={"username": "yok", "password": "yanlis"}, headers=HEADERS)
    assert wrong_password.status_code == unknown_user.status_code == 401
    assert wrong_password.json() == unknown_user.json()


def test_login_sets_strict_http_only_cookie(client):
    response = client.post("/api/auth/login", json=DEMO_USER, headers=HEADERS)
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/api/auth/me").json() == {"user": {"username": "ezar"}}


def test_login_rate_limit_after_repeated_failures(client):
    for _ in range(8):
        assert client.post("/api/auth/login", json={**DEMO_USER, "password": "yanlis"}, headers=HEADERS).status_code == 401
    blocked = client.post("/api/auth/login", json=DEMO_USER, headers=HEADERS)
    assert blocked.status_code == 429


def test_state_changes_require_matching_origin(auth_client):
    missing = auth_client.post("/api/auth/logout", json={})
    foreign = auth_client.post("/api/auth/logout", json={}, headers={"Origin": "https://kotu.example"})
    assert missing.status_code == foreign.status_code == 403
    assert auth_client.get("/api/auth/me").status_code == 200


def test_json_content_type_is_required(auth_client):
    response = auth_client.post("/api/auth/logout", content=b"x=1", headers={**HEADERS, "Content-Type": "application/x-www-form-urlencoded"})
    assert response.status_code == 415


def test_oversized_body_is_rejected(auth_client):
    body = b'{"description":"' + b"a" * 410_000 + b'"}'
    response = auth_client.post("/api/sites", content=body, headers={**HEADERS, "Content-Type": "application/json"})
    assert response.status_code == 413


def test_logout_invalidates_session(auth_client):
    assert auth_client.post("/api/auth/logout", json={}, headers=HEADERS).status_code == 200
    assert auth_client.get("/api/auth/me").status_code == 401


def test_password_change_requires_current_password_and_min_length(auth_client):
    wrong = auth_client.post("/api/auth/password", json={"currentPassword": "yanlis", "newPassword": "yeni-guclu-parola-2027"}, headers=HEADERS)
    assert wrong.status_code == 403
    short = auth_client.post("/api/auth/password", json={"currentPassword": DEMO_USER["password"], "newPassword": "kisa"}, headers=HEADERS)
    assert short.status_code == 422
    ok = auth_client.post("/api/auth/password", json={"currentPassword": DEMO_USER["password"], "newPassword": "yeni-guclu-parola-2027"}, headers=HEADERS)
    assert ok.status_code == 200
    auth_client.post("/api/auth/logout", json={}, headers=HEADERS)
    assert auth_client.post("/api/auth/login", json=DEMO_USER, headers=HEADERS).status_code == 401
    assert auth_client.post("/api/auth/login", json={**DEMO_USER, "password": "yeni-guclu-parola-2027"}, headers=HEADERS).status_code == 200


def test_example_mode_blocks_external_actions(auth_client):
    for path in ("/api/sites/demo-store/scan", "/api/sites/demo-store/connect", "/api/settings/test"):
        assert auth_client.post(path, json={}, headers=HEADERS).status_code == 409, path
