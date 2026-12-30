"""Signing in, sessions, and who may open what."""
from __future__ import annotations

import time
from urllib.parse import parse_qs, urlsplit

import pytest
from requests import ConnectionError as NoConnection

from app import config, security
from app.routes.auth import STATE_COOKIE

PUBLIC = {
    "/", "/shared", "/privacy", "/offline", "/sw.js", "/favicon.ico", "/api/health",
    "/api/auth/status", "/api/auth/google/start", "/api/auth/google/callback", "/api/auth/logout",
}


def start(browser, page="/"):
    """Click on "Continue with Google". Returns the address at Google."""
    response = browser.get("/api/auth/google/start", params={"next": page}, follow_redirects=False)
    assert response.status_code == 302
    return {key: values[0] for key, values in parse_qs(urlsplit(response.headers["location"]).query).items()}


def come_back(browser, state, **params):
    params = {"code": "abc", **params}
    return browser.get("/api/auth/google/callback", params={"state": state, **params}, follow_redirects=False)


def test_every_address_needs_a_session_unless_it_is_meant_to_be_public(cloud, app):
    browser, checked = cloud(""), 0
    for path, methods in app.openapi()["paths"].items():
        for method in methods:
            address = path.replace("{table}", "parties").replace("{path}", "a/b.jpg")
            for name in ("owner_id", "token", "record_id", "product_id", "lot_id", "bill_id", "doc_id", "payment_id"):
                address = address.replace(f"{{{name}}}", "1")
            response = browser.request(method.upper(), address, follow_redirects=False)
            if path in PUBLIC:
                assert response.status_code < 400 or path.startswith("/api/auth/google"), (method, path)
            else:
                assert response.status_code == 401 and response.json()["code"] == "sign_in_required", (method, path, response.status_code)
                checked += 1
    assert checked > 40


def test_sign_in(cloud, google):
    google.profile = {"email": "Owner@Example.com", "email_verified": True, "name": "Asha Rao"}
    browser = cloud("")
    query = start(browser)
    assert query["redirect_uri"] == "https://shop.example/api/auth/google/callback" and "drive.file" in query["scope"]
    response = come_back(browser, query["state"])
    assert response.headers["location"] == "/"
    cookie = next(value for value in response.headers.get_list("set-cookie") if value.startswith(security.SESSION_COOKIE))
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
    status = browser.get("/api/auth/status").json()
    assert status["authenticated"] and status["user"]["email"] == "owner@example.com" and status["user"]["display_name"] == "Asha Rao"
    assert browser.get("/api/meta").json()["settings"]["business_name"] == "Asha Rao"
    assert browser.post("/api/auth/logout").status_code == 200
    assert browser.get("/api/meta").status_code == 401


@pytest.mark.parametrize(("page", "expected"), [
    ("/shared", "/shared"), ("//evil.example", "/"), ("/\\evil.example", "/"), ("https://evil.example", "/"), ("/a?b=//c", "/"),
])
def test_returns_only_to_own_pages(cloud, page, expected):
    browser = cloud("")
    assert come_back(browser, start(browser, page)["state"]).headers["location"] == expected


@pytest.mark.parametrize(("change", "reason"), [
    ({"error": "access_denied"}, "cancelled"),
    ({"error": "server_error"}, "google_error"),
    ({"code": ""}, "expired"),
])
def test_problems_reported_by_google(cloud, change, reason):
    browser = cloud("")
    assert come_back(browser, start(browser)["state"], **change).headers["location"] == f"/?auth_error={reason}"


def test_answer_that_was_not_asked_for(cloud):
    browser = cloud("")
    assert come_back(browser, "guess|/").headers["location"] == "/?auth_error=expired"
    start(browser)
    assert come_back(browser, "guess|/é").headers["location"].endswith("auth_error=expired")
    assert browser.get("/api/auth/status").json()["authenticated"] is False


def test_drive_permission_left_unticked(cloud, google):
    google.scope = "openid email profile"
    browser = cloud("")
    assert come_back(browser, start(browser)["state"]).headers["location"] == "/?auth_error=drive_not_allowed"


def test_google_does_not_answer(cloud, google):
    browser = cloud("")
    state = start(browser)["state"]
    google.fail(lambda call: "oauth2" in call.host, NoConnection)
    assert come_back(browser, state).headers["location"] == "/?auth_error=google_unreachable"
    google.recover()
    state = start(browser)["state"]
    google.fail(lambda call: "openidconnect" in call.host, 500)
    assert come_back(browser, state).headers["location"] == "/?auth_error=google_error"


def test_unverified_address(cloud, google):
    google.profile = {"email": "victim@example.com", "email_verified": False}
    browser = cloud("")
    assert come_back(browser, start(browser)["state"]).headers["location"] == "/?auth_error=no_email"


@pytest.mark.parametrize("cookie", [
    "x", ".", "a.b", "é.ü", "e30.0000", "." * 5000, "eyJ1aWQiOiJ4In0." + "0" * 64,
])
def test_forged_session(cloud, cookie):
    browser = cloud("")
    response = browser.get("/api/meta", headers={"Cookie": f"{security.SESSION_COOKIE}={cookie}".encode()})
    assert response.status_code == 401


def test_session_expires_and_is_renewed(cloud, monkeypatch):
    browser = cloud("asha@example.com")
    now = time.time()
    assert "set-cookie" not in browser.get("/api/auth/status").headers
    monkeypatch.setattr("app.security.time.time", lambda: now + security.SESSION_MAX_AGE * 0.6)
    assert security.SESSION_COOKIE in browser.get("/api/auth/status").headers["set-cookie"]
    old = cloud("asha@example.com")
    monkeypatch.setattr("app.security.time.time", lambda: now + security.SESSION_MAX_AGE * 2)
    assert old.get("/api/meta").status_code == 401


def test_revoked_access(cloud, google):
    google.tokens_valid = False
    response = cloud("asha@example.com").get("/api/meta")
    assert response.status_code == 401 and "Sign in with Google again" in response.json()["detail"]


def test_token_in_the_cookie_is_encrypted():
    cookie = security.create_session(security.User("g_1", "g_1", "A", refresh_token="top-secret"))
    assert "top-secret" not in cookie and "dG9wLXNlY3JldA" not in cookie
    assert security.read_session(cookie).refresh_token == "top-secret"


def test_on_the_internet_nothing_works_without_a_secret(client, monkeypatch):
    monkeypatch.setattr(config, "IS_VERCEL", True)
    monkeypatch.setattr(config, "SESSION_SECRET", "")
    security._secret.cache_clear()
    status = client.get("/api/auth/status").json()
    assert "Google sign-in is not set up" in status["setup_problem"] and not status["authenticated"]
    assert client.get("/api/health").json()["configured"] is False
    response = client.get("/api/meta", cookies={security.SESSION_COOKIE: "a.b"})
    assert response.status_code == 503 and response.json()["code"] == "not_configured"
    assert client.get("/api/meta", cookies={security.SESSION_COOKIE: ""}).status_code == 401
    security._secret.cache_clear()


def test_google_secret_signs_the_cookies_when_there_is_no_other(monkeypatch):
    monkeypatch.setattr(config, "IS_VERCEL", True)
    monkeypatch.setattr(config, "SESSION_SECRET", "")
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "google-secret")
    security._secret.cache_clear()
    cookie = security.create_session(security.User("g_1", "g_1", "A", refresh_token="token"))
    assert security._secret() != b"google-secret"
    security._secret.cache_clear()  # on another server
    assert security.read_session(cookie).refresh_token == "token"
    monkeypatch.setattr(config, "GOOGLE_CLIENT_SECRET", "another-secret")
    security._secret.cache_clear()
    assert security.read_session(cookie) is None
    security._secret.cache_clear()


def test_own_computer_without_sign_in(client):
    status = client.get("/api/auth/status").json()
    assert status["authenticated"] and not status["auth_required"]
    assert client.get("/api/meta").status_code == 200


@pytest.mark.parametrize(("host", "allowed"), [
    ("localhost:8000", True), ("127.0.0.1:8000", True), ("192.168.1.7:8000", True), ("[::1]:8000", True), ("SHOP-PC", True),
    ("shop-pc.local", True), ("evil.example", False), ("evil.example:8000", False), ("192.168.1.7.evil.example", False),
])
def test_other_names_for_this_computer(client, host, allowed):
    """A website that points its own domain at 127.0.0.1 must not be able to read anything."""
    response = client.get("/api/meta", headers={"Host": host})
    assert (response.status_code == 200) is allowed
    if not allowed:
        assert response.json()["code"] == "unknown_host"


def test_secret_on_own_computer_survives_a_restart(app, monkeypatch):
    monkeypatch.setattr(config, "SESSION_SECRET", "")
    security._secret.cache_clear()
    cookie = security.create_session(security.LOCAL_OWNER)
    security._secret.cache_clear()
    assert security.read_session(cookie) is not None
    security._secret.cache_clear()


def test_state_cookie_is_removed_afterwards(cloud):
    browser = cloud("")
    response = come_back(browser, start(browser)["state"])
    assert any(value.startswith(f'{STATE_COOKIE}=""') for value in response.headers.get_list("set-cookie"))
