"""Whisparr webhook receiver."""

from __future__ import annotations

import base64
import hmac
import json
import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Request, Response

from companion.context import Context

log = logging.getLogger(__name__)
router = APIRouter()

KNOWN_EVENTS = {
    "Test",
    "Grab",
    "Download",
    "Rename",
    "MovieAdded",
    "MovieDelete",
    "MovieFileDelete",
    "Health",
    "HealthRestored",
    "ApplicationUpdate",
    "ManualInteractionRequired",
}
EVENT_LEVEL = {
    "Health": "warning",
    "ManualInteractionRequired": "warning",
    "ApplicationUpdate": "info",
    "Download": "info",
}


def check_secret(request: Request, secret: str) -> bool:
    if not secret:
        return False
    candidates: list[str] = []
    token = request.query_params.get("token")
    if token:
        candidates.append(token)
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth[6:]).decode()
            candidates.append(decoded.split(":", 1)[1] if ":" in decoded else decoded)
        except (ValueError, UnicodeDecodeError):
            pass
    return any(hmac.compare_digest(c.encode(), secret.encode()) for c in candidates)


def build_message(event_type: str, payload: dict[str, Any], include_titles: bool) -> str:
    """Counts/statuses only; the title is added solely when explicitly enabled."""
    labels = {
        "Download": "Import voltooid" + (" (upgrade)" if payload.get("isUpgrade") else ""),
        "Health": "Health-probleem gemeld door Whisparr",
        "HealthRestored": "Health-probleem opgelost",
        "ManualInteractionRequired": "Handmatige actie vereist",
        "ApplicationUpdate": "Whisparr is bijgewerkt",
        "Grab": "Release opgehaald",
    }
    msg = labels.get(event_type, f"Event: {event_type}")
    if include_titles:
        title = (payload.get("movie") or {}).get("title")
        if title:
            msg += f" – {title}"
    return msg


async def _notify(ctx: Context, event_type: str, payload: dict[str, Any]) -> None:
    allowed = ctx.settings.notify_event_set
    selected = event_type in allowed or (event_type == "HealthRestored" and "Health" in allowed)
    if not selected:
        return
    level = "info" if event_type == "HealthRestored" else EVENT_LEVEL.get(event_type, "info")
    msg = build_message(event_type, payload, ctx.settings.notify_include_titles)
    await ctx.notifier.send("Companion", msg, level, event_type)


@router.post("/webhook/whisparr")
async def whisparr_webhook(
    request: Request, background: BackgroundTasks, response: Response
) -> dict[str, str]:
    ctx: Context = request.app.state.ctx
    if not check_secret(request, ctx.settings.webhook_secret):
        response.status_code = 401
        return {}
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise ValueError
    except ValueError:
        response.status_code = 400
        return {"status": "ongeldige payload"}
    raw_type = str(payload.get("eventType", ""))
    event_type = raw_type if raw_type in KNOWN_EVENTS else "unknown"
    movie = payload.get("movie") or {}
    movie_id = movie.get("id")
    download_id = payload.get("downloadId")
    ctx.db.add_event(
        event_type,
        int(movie_id) if isinstance(movie_id, int) else None,
        str(download_id) if download_id else None,
        bool(movie.get("stashId")),
        bool(payload.get("isUpgrade")),
        json.dumps(payload) if ctx.settings.store_raw_payloads else None,
    )
    log.info("webhook ontvangen: event=%s movie_id=%s", event_type, movie_id)
    background.add_task(_notify, ctx, event_type, payload)
    return {"status": "ok"}
