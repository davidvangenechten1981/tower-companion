from __future__ import annotations

import base64

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from companion.config import Settings
from companion.context import Context
from companion.main import create_app
from tests.conftest import fixture


@pytest.fixture
def client(settings: Settings, ctx: Context) -> TestClient:
    return TestClient(create_app(settings, ctx, run_scheduler=False))


def basic(pw: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"x:{pw}".encode()).decode()}


def test_wrong_secret_gives_401(client: TestClient) -> None:
    assert client.post("/webhook/whisparr", json={"eventType": "Test"}).status_code == 401
    r = client.post("/webhook/whisparr", json={"eventType": "Test"}, headers=basic("fout"))
    assert r.status_code == 401
    assert r.text in ("{}", "")


def test_empty_server_secret_never_accepts(settings: Settings, ctx: Context) -> None:
    settings.webhook_secret = ""
    app = TestClient(create_app(settings, ctx, run_scheduler=False))
    assert app.post("/webhook/whisparr?token=", json={}).status_code == 401


@respx.mock
@pytest.mark.parametrize("event", ["Test", "Grab", "Download", "Health", "Whatever"])
def test_events_stored(client: TestClient, ctx: Context, event: str) -> None:
    respx.post("http://notify.test/hook").mock(return_value=httpx.Response(200))
    payload = fixture("webhook_download.json") | {"eventType": event}
    r = client.post("/webhook/whisparr?token=hook-secret", json=payload)
    assert r.status_code == 200
    ev = ctx.db.list_events()[0]
    assert ev["event_type"] == (event if event != "Whatever" else "unknown")
    assert ev["has_stash_id"] == 1
    assert ev["raw_payload"] is None  # off by default


@respx.mock
def test_basic_auth_and_no_titles_in_notification(client: TestClient) -> None:
    route = respx.post("http://notify.test/hook").mock(return_value=httpx.Response(200))
    r = client.post("/webhook/whisparr", json=fixture("webhook_download.json"), headers=basic("hook-secret"))
    assert r.status_code == 200
    body = route.calls[0].request.content.decode()
    for secret in ("Test Scene 001", "Studio A", "Performer A"):
        assert secret not in body
    assert "Import voltooid" in body


@respx.mock
def test_titles_only_when_enabled(settings: Settings, ctx: Context) -> None:
    settings.notify_include_titles = True
    route = respx.post("http://notify.test/hook").mock(return_value=httpx.Response(200))
    app = TestClient(create_app(settings, ctx, run_scheduler=False))
    app.post("/webhook/whisparr?token=hook-secret", json=fixture("webhook_download.json"))
    assert "Test Scene 001" in route.calls[0].request.content.decode()


def test_raw_payload_only_when_enabled(settings: Settings, ctx: Context) -> None:
    settings.store_raw_payloads = True
    app = TestClient(create_app(settings, ctx, run_scheduler=False))
    app.post("/webhook/whisparr?token=hook-secret", json={"eventType": "Test"})
    assert ctx.db.list_events()[0]["raw_payload"]


def test_invalid_json(client: TestClient) -> None:
    r = client.post("/webhook/whisparr?token=hook-secret", content=b"nope")
    assert r.status_code == 400


def test_healthz(client: TestClient) -> None:
    assert client.get("/healthz").status_code == 200
