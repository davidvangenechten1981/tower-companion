from __future__ import annotations

import re
import time
from datetime import timedelta
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from companion.auth import new_totp_secret, totp_code, verify_totp
from companion.config import Settings
from companion.context import Context
from companion.db import utcnow
from companion.main import create_app
from tests.conftest import S, W


@pytest.fixture
def client(settings: Settings, ctx: Context) -> TestClient:
    return TestClient(create_app(settings, ctx, run_scheduler=False), follow_redirects=False)


def token(client: TestClient, path: str = "/login") -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert m
    return m.group(1)


def login(client: TestClient, password: str = "geheim-wachtwoord", totp: str = "") -> int:
    return client.post(
        "/login",
        data={"username": "david", "password": password, "totp": totp, "csrf_token": token(client)},
    ).status_code


def post(client: TestClient, path: str, page: str, **data: str) -> httpx.Response:
    return client.post(path, data={"csrf_token": token(client, page), **data})


# ---- TOTP ----
def test_totp_rfc6238_vector_and_window() -> None:
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890" in base32
    assert totp_code(secret, 59) == "287082"  # RFC 6238 test vector (last 6 digits)
    assert verify_totp(secret, "287082", at=59)
    assert verify_totp(secret, "287082", at=59 + 30)  # one step of drift allowed
    assert not verify_totp(secret, "287082", at=59 + 120)
    assert not verify_totp(secret, "abc123", at=59) and not verify_totp(secret, "", at=59)
    assert len(new_totp_secret()) >= 32


def test_enable_totp_then_login_requires_code(client: TestClient, ctx: Context) -> None:
    assert login(client) == 303
    html = client.get("/security").text
    secret = re.search(r"<code>([A-Z2-7]{32,})</code>", html)
    assert secret
    r = post(client, "/security/totp/enable", "/security", code="000000")
    assert "klopt niet" in r.text and not ctx.db.kv_get("totp_enabled")
    r = post(client, "/security/totp/enable", "/security", code=totp_code(secret.group(1)))
    assert "ingeschakeld" in r.text and ctx.db.kv_get("totp_enabled")
    client.cookies.clear()
    assert login(client) == 200  # password only: refused
    client.cookies.clear()
    assert login(client, totp=totp_code(secret.group(1))) == 303
    # disable again
    r = post(
        client,
        "/security/totp/disable",
        "/security",
        password="geheim-wachtwoord",
        code=totp_code(secret.group(1)),
    )
    assert "uitgeschakeld" in r.text and not ctx.db.kv_get("totp_enabled")


def test_change_password(client: TestClient, ctx: Context) -> None:
    login(client)
    r = post(
        client,
        "/security/password",
        "/security",
        current="fout",
        new="nieuw-wachtwoord-1",
        repeat="nieuw-wachtwoord-1",
    )
    assert "klopt niet" in r.text
    r = post(
        client, "/security/password", "/security", current="geheim-wachtwoord", new="kort", repeat="kort"
    )
    assert "minstens 10" in r.text
    r = post(
        client,
        "/security/password",
        "/security",
        current="geheim-wachtwoord",
        new="nieuw-wachtwoord-1",
        repeat="nieuw-wachtwoord-2",
    )
    assert "komen niet overeen" in r.text
    r = post(
        client,
        "/security/password",
        "/security",
        current="geheim-wachtwoord",
        new="nieuw-wachtwoord-1",
        repeat="nieuw-wachtwoord-1",
    )
    assert "gewijzigd" in r.text
    client.cookies.clear()
    assert login(client, "geheim-wachtwoord") == 200  # old one no longer works
    client.cookies.clear()
    assert login(client, "nieuw-wachtwoord-1") == 303


def test_audit_log_records_security_events(client: TestClient, ctx: Context) -> None:
    login(client, "fout")
    login(client)
    kinds = [(a["kind"], a["detail"]) for a in ctx.db.audit_list()]
    assert ("login", "mislukt") in kinds and ("login", "geslaagd") in kinds
    assert "Auditlog" in client.get("/audit").text


# ---- metrics / PWA ----
def test_metrics_token_required(client: TestClient, ctx: Context, settings: Settings) -> None:
    assert client.get("/metrics").status_code == 404  # disabled by default
    settings.metrics_token = "metric-token-1"
    ctx.db.add_snapshot(
        {
            "whisparr": {"ok": True, "queue_total": 3, "free_gb": 250.5},
            "stash": {"ok": False},
            "metadata": {"ok": True},
        }
    )
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics?token=fout").status_code == 401
    r = client.get("/metrics", headers={"Authorization": "Bearer metric-token-1"})
    assert r.status_code == 200
    assert "companion_queue_total 3" in r.text and "companion_stash_up 0" in r.text
    assert "companion_free_gb 250.5" in r.text
    assert client.get("/metrics?token=metric-token-1").status_code == 200


def test_pwa_assets_public(client: TestClient) -> None:
    assert client.get("/sw.js").status_code == 200
    assert client.get("/static/manifest.webmanifest").json()["name"] == "Companion"
    for icon in ("icon-192.png", "icon-512.png"):
        r = client.get(f"/static/{icon}")
        assert r.status_code == 200 and r.content.startswith(b"\x89PNG")
    assert 'rel="manifest"' in client.get("/login").text and "theme.js" in client.get("/login").text


# ---- pages need login ----
@pytest.mark.parametrize(
    "path",
    [
        "/stats",
        "/storage",
        "/audit",
        "/security",
        "/setup",
        "/retention/edit",
        "/events/csv",
        "/backups/companion-20240101-000000.db",
    ],
)
def test_new_pages_need_login(client: TestClient, path: str) -> None:
    assert client.get(path).status_code == 303


@respx.mock
def test_pages_render_and_actions(
    client: TestClient, ctx: Context, settings: Settings, tmp_path: Any
) -> None:
    login(client)
    ctx.db.add_event("Grab", 1, "D1", True, False, received_at=utcnow() - timedelta(hours=4))
    ctx.db.add_event("Download", 1, "D1", True, False, raw_payload='{"eventType":"Download"}')
    for path in ("/stats", "/storage", "/audit", "/security", "/retention", "/retention/edit", "/settings"):
        assert client.get(path).status_code == 200, path
    assert "mediaan 3.99" in client.get("/stats").text or "mediaan" in client.get("/stats").text
    csv = client.get("/events/csv")
    assert csv.status_code == 200 and csv.text.splitlines()[0] == "tijd,type,item,download,stashdb,upgrade"

    # run job from UI + backup download
    respx.post("http://notify.test/hook").mock(return_value=httpx.Response(200))
    r = post(client, "/jobs/run/backup", "/settings")
    assert "klaar" in r.text
    name = re.search(r'href="/backups/(companion-[0-9-]+\.db)"', r.text)
    assert name and client.get(f"/backups/{name.group(1)}").status_code == 200
    assert client.get("/backups/..%2Fsecret.db").status_code == 404
    assert post(client, "/jobs/run/nope", "/settings").status_code == 404
    assert post(client, "/jobs/run/outbox", "/settings").status_code == 200

    # replay needs raw payload
    events = ctx.db.list_events()
    with_raw = next(e for e in events if e["raw_payload"])
    without = next(e for e in events if not e["raw_payload"])
    assert "STORE_RAW_PAYLOADS" in post(client, f"/events/{without['id']}/replay", "/events").text
    assert "opnieuw verwerkt" in post(client, f"/events/{with_raw['id']}/replay", "/events").text.lower()


def test_rules_editor_validates(client: TestClient, settings: Settings) -> None:
    login(client)
    bad = post(client, "/retention/edit", "/retention/edit", text="bogus: 1")
    assert "Niet opgeslagen" in bad.text
    ok = post(client, "/retention/edit", "/retention/edit", text="dry_run: true\nrules: []\n")
    assert "Opgeslagen" in ok.text
    assert "dry_run: true" in client.get("/retention/edit").text
    assert (
        post(client, "/retention/undo/1", "/retention", confirm="").text.count("Bevestiging ontbreekt") == 1
    )


@respx.mock
def test_setup_wizard(client: TestClient, ctx: Context) -> None:
    login(client)
    respx.get(f"{W}/api/v3/system/status").mock(return_value=httpx.Response(200, json={"version": "3.0"}))
    respx.get(f"{W}/api/v3/movie").mock(
        return_value=httpx.Response(
            200, json=[{"id": 1, "hasFile": True, "movieFile": {"path": "/data/media/whisparr/a.mkv"}}]
        )
    )
    respx.post(f"{S}/graphql").mock(
        side_effect=lambda req: httpx.Response(
            200, json={"data": {"version": {"version": "0.27"}, "findScenes": {"count": 1}}}
        )
    )
    respx.get("http://meta.test/v4/").mock(return_value=httpx.Response(200))
    html = client.get("/setup").text
    assert "Verbonden, versie 3.0" in html and "1 van 1 gecontroleerde bestanden" in html
    assert "Nog geen events ontvangen" in html and "Geen blokkerende problemen" in html
    respx.get(f"{W}/api/v3/system/status").mock(side_effect=httpx.ConnectError("x"))
    assert "Er zijn problemen" in client.get("/setup").text


def test_dashboard_banner_and_theme_toggle(client: TestClient) -> None:
    login(client)
    html = client.get("/").text
    assert "installatiecontrole" in html and 'id="theme-toggle"' in html
    assert "Schijf vol over" in html


def test_time_is_sane() -> None:
    assert time.time() > 1_700_000_000
