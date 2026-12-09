from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from companion.auth import hash_password, verify_password
from companion.config import Settings
from companion.context import Context
from companion.main import create_app


@pytest.fixture
def client(settings: Settings, ctx: Context) -> TestClient:
    return TestClient(create_app(settings, ctx, run_scheduler=False), follow_redirects=False)


def token(client: TestClient, path: str = "/login") -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert m
    return m.group(1)


def login(client: TestClient, password: str = "geheim-wachtwoord", user: str = "david") -> int:
    return client.post(
        "/login", data={"username": user, "password": password, "csrf_token": token(client)}
    ).status_code


def test_password_hash_roundtrip() -> None:
    h = hash_password("abc")
    assert verify_password("abc", h) and not verify_password("abd", h)
    assert not verify_password("abc", "geen-hash")


@pytest.mark.parametrize("path", ["/", "/alerts", "/events", "/retention", "/qa", "/settings", "/ui/tiles"])
def test_redirect_without_login(client: TestClient, path: str) -> None:
    r = client.get(path)
    assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_and_pages(client: TestClient) -> None:
    assert login(client) == 303
    for path in ("/", "/alerts", "/events", "/qa", "/settings", "/ui/tiles", "/retention"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "<title>Companion</title>" in r.text or path == "/ui/tiles"
    assert "whisparr" not in client.get("/").text.lower().split("<main>")[0]


def test_wrong_password_and_csrf(client: TestClient) -> None:
    assert login(client, "fout") == 200
    r = client.post("/login", data={"username": "david", "password": "geheim-wachtwoord", "csrf_token": "x"})
    assert r.status_code == 400  # CSRF enforced
    r = client.post("/login", data={"username": "david", "password": "geheim-wachtwoord"})
    assert r.status_code == 400


def test_rate_limit_after_five_failures(client: TestClient) -> None:
    for _ in range(5):
        login(client, "fout")
    r = client.post(
        "/login", data={"username": "david", "password": "geheim-wachtwoord", "csrf_token": token(client)}
    )
    assert r.status_code == 200 and "Te veel pogingen" in r.text


def test_post_requires_csrf(client: TestClient) -> None:
    login(client)
    assert client.post("/settings/test-notify", data={}).status_code == 400
    assert client.post("/alerts/1/ignore", data={"csrf_token": "fout"}).status_code == 400
    assert client.post("/logout", data={}).status_code == 400


def test_alert_ignore_flow(client: TestClient, ctx: Context) -> None:
    login(client)
    aid = ctx.db.create_alert("k", "health", "warning", "x", "Testmelding")
    t = token(client, "/alerts")
    assert client.post(f"/alerts/{aid}/ignore", data={"csrf_token": t}).status_code == 303
    assert ctx.db.open_alert("k")["ignored"] == 1  # type: ignore[index]


def test_settings_mask_secrets(client: TestClient) -> None:
    login(client)
    html = client.get("/settings").text
    for secret in ("wkey-12345", "skey-12345", "hook-secret", "sessie-geheim-123"):
        assert secret not in html


def test_only_healthz_and_webhook_open(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200
    assert client.get("/docs").status_code == 404 and client.get("/openapi.json").status_code == 404


def test_missing_settings_reported_in_dutch() -> None:
    errors = Settings(data_dir=".").missing_for_serve()
    assert any("WHISPARR_API_KEY" in e for e in errors) and all(e.startswith("Verplichte") for e in errors)
