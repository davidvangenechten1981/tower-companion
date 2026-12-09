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
    assert not await Notifier(settings).send("T", "m", "info")
