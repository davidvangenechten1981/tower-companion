from __future__ import annotations

import httpx
import respx

from companion.config import Settings
from companion.notify import Notifier


@respx.mock
async def test_ntfy_headers_and_bearer(settings: Settings) -> None:
    settings.notify_type, settings.notify_url, settings.notify_token = "ntfy", "http://n.test/t", "tk"
    route = respx.post("http://n.test/t").mock(return_value=httpx.Response(200))
    assert await Notifier(settings).send("Titel", "bericht", "critical")
    h = route.calls[0].request.headers
    assert h["Title"] == "Titel" and h["Priority"] == "5" and h["Authorization"] == "Bearer tk"


@respx.mock
async def test_pushover_discord_webhook(settings: Settings) -> None:
    po = respx.post("https://api.pushover.net/1/messages.json").mock(return_value=httpx.Response(200))
    settings.notify_type, settings.pushover_user, settings.pushover_token = "pushover", "u", "t"
    assert await Notifier(settings).send("T", "m", "warning")
    assert b"user=u" in po.calls[0].request.content
    settings.notify_type, settings.notify_url = "discord", "http://d.test/hook"
    dc = respx.post("http://d.test/hook").mock(return_value=httpx.Response(204))
    assert await Notifier(settings).send("T", "m", "warning")
    assert b'"content"' in dc.calls[0].request.content
    settings.notify_type, settings.notify_url = "webhook", "http://w.test/hook"
    wh = respx.post("http://w.test/hook").mock(return_value=httpx.Response(200))
    assert await Notifier(settings).send("T", "m", "warning", "ev")
    assert b'"event":"ev"' in wh.calls[0].request.content.replace(b" ", b"")


async def test_none_and_min_level(settings: Settings) -> None:
    settings.notify_type = "none"
    assert not await Notifier(settings).send("T", "m", "critical")
    settings.notify_type, settings.notify_min_level = "webhook", "critical"
    assert not await Notifier(settings).send("T", "m", "info")


@respx.mock
async def test_failure_never_raises(settings: Settings) -> None:
    respx.post("http://notify.test/hook").mock(side_effect=httpx.ConnectError("x"))
    assert not await Notifier(settings).send("T", "m", "info")  # no outbox: just False


# ---- outbox, quiet hours, bundling, second channel ----
from datetime import datetime, timedelta  # noqa: E402
from zoneinfo import ZoneInfo  # noqa: E402

from companion.context import Context  # noqa: E402
from companion.db import utcnow  # noqa: E402

HOOK = "http://notify.test/hook"


@respx.mock
async def test_failed_delivery_is_queued_and_retried(ctx: Context) -> None:
    route = respx.post(HOOK).mock(side_effect=[httpx.ConnectError("x"), httpx.Response(200)])
    assert await ctx.notifier.send("T", "bericht", "warning")
    assert ctx.db.outbox_count() == 1
    assert await ctx.notifier.flush() == (0, 0)  # retry not due yet (1 minute)
    row = ctx.db.outbox_due(utcnow() + timedelta(minutes=2))[0]
    ctx.db.outbox_retry(row["id"], 1, utcnow() - timedelta(seconds=1))
    assert await ctx.notifier.flush() == (1, 0)
    assert ctx.db.outbox_count() == 0 and route.call_count == 2


@respx.mock
async def test_gives_up_after_max_attempts(ctx: Context) -> None:
    respx.post(HOOK).mock(side_effect=httpx.ConnectError("x"))
    await ctx.notifier.send("T", "m", "warning")
    for _ in range(8):
        for row in ctx.db.outbox_due(utcnow() + timedelta(days=1)):
            ctx.db.outbox_retry(row["id"], row["attempts"], utcnow() - timedelta(seconds=1))
        await ctx.notifier.flush()
    assert ctx.db.outbox_count() == 0


def at_local(hhmm: str, tz: str = "Europe/Brussels") -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return datetime(2026, 6, 10, h, m, tzinfo=ZoneInfo(tz))


def test_quiet_hours_window_over_midnight(ctx: Context) -> None:
    ctx.settings.notify_quiet_start, ctx.settings.notify_quiet_end = "23:00", "07:00"
    n = ctx.notifier
    assert n.quiet_until(at_local("23:30")) is not None
    assert n.quiet_until(at_local("03:00")) is not None
    assert n.quiet_until(at_local("12:00")) is None
    end = n.quiet_until(at_local("03:00"))
    assert end is not None and end.astimezone(ZoneInfo("Europe/Brussels")).strftime("%H:%M") == "07:00"
    assert end.astimezone(ZoneInfo("Europe/Brussels")).day == 10
    nxt = n.quiet_until(at_local("23:30"))
    assert nxt is not None and nxt.astimezone(ZoneInfo("Europe/Brussels")).day == 11


@respx.mock
async def test_quiet_hours_hold_non_critical_only(ctx: Context, monkeypatch: object) -> None:
    ctx.settings.notify_quiet_start, ctx.settings.notify_quiet_end = "00:00", "23:59"
    route = respx.post(HOOK).mock(return_value=httpx.Response(200))
    await ctx.notifier.send("T", "rustig", "warning")
    assert route.call_count == 0 and ctx.db.outbox_count() == 1
    await ctx.notifier.send("T", "brand", "critical")
    assert route.call_count == 1
    await ctx.notifier.send("T", "digest", "info", force=True)
    assert route.call_count == 2


@respx.mock
async def test_bundling_combines_messages(ctx: Context) -> None:
    ctx.settings.notify_bundle_minutes = 5
    route = respx.post(HOOK).mock(return_value=httpx.Response(200))
    for i in range(3):
        await ctx.notifier.send("T", f"melding {i}", "warning")
    await ctx.notifier.send("T", "kritiek", "critical")  # never bundled
    assert route.call_count == 1 and ctx.db.outbox_count() == 3
    for row in ctx.db.outbox_due(utcnow() + timedelta(minutes=10)):
        ctx.db.outbox_retry(row["id"], 0, utcnow() - timedelta(seconds=1))
    assert await ctx.notifier.flush() == (3, 0)
    assert route.call_count == 2
    body = route.calls[1].request.content.decode()
    assert "3 meldingen" in body and "melding 0" in body and "melding 2" in body


@respx.mock
async def test_second_channel_has_own_min_level(ctx: Context) -> None:
    ctx.settings.notify2_type, ctx.settings.notify2_url = "ntfy", "http://second.test/t"
    ctx.settings.notify2_min_level = "critical"
    first = respx.post(HOOK).mock(return_value=httpx.Response(200))
    second = respx.post("http://second.test/t").mock(return_value=httpx.Response(200))
    await ctx.notifier.send("T", "m", "warning")
    assert first.call_count == 1 and second.call_count == 0
    await ctx.notifier.send("T", "m", "critical")
    assert first.call_count == 2 and second.call_count == 1
    assert await ctx.notifier.send_test()
