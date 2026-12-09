from __future__ import annotations

import pathlib
import re
import xml.dom.minidom

from companion.config import Settings

ROOT = pathlib.Path(__file__).parent.parent


def env_names() -> set[str]:
    return set(re.findall(r"^([A-Z0-9_]+)=", (ROOT / ".env.example").read_text("utf-8"), re.M))


def test_env_example_matches_settings() -> None:
    fields = {k.upper() for k in Settings.model_fields} - {"HTTP_RETRY_BACKOFF"}
    assert env_names() == fields


def test_unraid_template_matches_env_example() -> None:
    doc = xml.dom.minidom.parse(str(ROOT / "unraid" / "tower-companion.xml"))
    names = {c.getAttribute("Target") for c in doc.getElementsByTagName("Config")}
    assert env_names() <= names


def test_all_secret_settings_are_masked_in_ui() -> None:
    s = Settings(
        notify2_token="n2tok-123",
        notify2_pushover_user="u2-123",
        notify2_pushover_token="p2-123",
        sabnzbd_api_key="sabkey-123",
        prowlarr_api_key="prokey-123",
        metrics_token="metrics-123",
        whisparr_api_key="wkey-123",
    )
    shown = " ".join(s.masked().values())
    for secret in ("n2tok-123", "u2-123", "p2-123", "sabkey-123", "prokey-123", "metrics-123", "wkey-123"):
        assert secret not in shown
    assert set(["n2tok-123", "sabkey-123", "metrics-123"]) <= set(s.secrets())


def test_new_validation_messages() -> None:
    base = dict(
        whisparr_url="x",
        whisparr_api_key="x",
        stash_url="x",
        stash_api_key="x",
        webhook_secret="x",
        ui_password_hash="x",
        session_secret="x",
    )
    assert Settings(**base).missing_for_serve() == []  # type: ignore[arg-type]
    errs = Settings(
        **base, notify_quiet_start="25:00", notify_quiet_end="07:00", notify2_type="ntfy"
    ).missing_for_serve()  # type: ignore[arg-type]
    assert any("NOTIFY_QUIET_START" in e for e in errs) and any("NOTIFY2_URL" in e for e in errs)
    errs = Settings(**base, notify_quiet_start="23:00").missing_for_serve()  # type: ignore[arg-type]
    assert any("allebei" in e for e in errs)
