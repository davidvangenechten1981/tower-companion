"""Machine endpoints: Prometheus metrics (token) and the PWA service worker."""

from __future__ import annotations

import hmac
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, PlainTextResponse, Response

from companion.context import Context

router = APIRouter()
STATIC = Path(__file__).parent.parent / "static"


def _num(v: object) -> float | None:
    return float(v) if isinstance(v, int | float) and not isinstance(v, bool) else None


@router.get("/sw.js", include_in_schema=False)
async def service_worker() -> FileResponse:
    return FileResponse(STATIC / "sw.js", media_type="text/javascript")


@router.get("/metrics", response_model=None, include_in_schema=False)
async def metrics(request: Request) -> Response:
    ctx: Context = request.app.state.ctx
    token = ctx.settings.metrics_token
    if not token:
        return PlainTextResponse("niet gevonden", status_code=404)
    given = request.query_params.get("token", "")
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        given = auth[7:]
    if not hmac.compare_digest(given.encode(), token.encode()):
        return PlainTextResponse("", status_code=401)
    snap = ctx.db.latest_snapshot() or {}
    w, st, meta = snap.get("whisparr", {}), snap.get("stash", {}), snap.get("metadata", {})
    values: list[tuple[str, str, float | None]] = [
        ("companion_whisparr_up", "Whisparr bereikbaar", 1.0 if w.get("ok") else 0.0),
        ("companion_stash_up", "Stash bereikbaar", 1.0 if st.get("ok") else 0.0),
        ("companion_metadata_up", "Metadata-API bereikbaar", 1.0 if meta.get("ok") else 0.0),
        ("companion_queue_total", "Items in wachtrij", _num(w.get("queue_total"))),
        ("companion_missing_total", "Ontbrekende items", _num(w.get("missing"))),
        ("companion_cutoff_total", "Cutoff niet gehaald", _num(w.get("cutoff"))),
        ("companion_free_gb", "Vrije ruimte in GB", _num(w.get("free_gb"))),
        ("companion_stash_scenes", "Stash-scènes", _num(st.get("scenes_total"))),
        ("companion_open_alerts", "Open waarschuwingen", float(len(ctx.db.open_alerts()))),
        ("companion_outbox_size", "Wachtende meldingen", float(ctx.db.outbox_count())),
        ("companion_events_total", "Opgeslagen webhook-events", float(ctx.db.count_events())),
    ]
    lines = []
    for name, helptext, value in values:
        if value is None:
            continue
        lines += [f"# HELP {name} {helptext}", f"# TYPE {name} gauge", f"{name} {value:g}"]
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
