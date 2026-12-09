"""Daily digest: counts only."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from companion.context import Context
from companion.db import utcnow


def _n(v: Any) -> str:
    return "onbekend" if v is None else str(v)


def build_digest(ctx: Context, qa_counts: dict[str, int] | None = None) -> str:
    db = ctx.db
    since = utcnow() - timedelta(hours=24)
    imports = db.count_events_since("Download", since, upgrade=False)
    upgrades = db.count_events_since("Download", since, upgrade=True)
    grabs = db.count_events_since("Grab", since)
    snap = db.latest_snapshot() or {}
    w, st, meta = snap.get("whisparr", {}), snap.get("stash", {}), snap.get("metadata", {})
    health_open = len([h for h in w.get("health", []) if h.get("type") in {"warning", "error"}])
    qa_counts = qa_counts or db.kv_get("qa_counts", {})
    lines = [
        "Dagelijkse samenvatting",
        f"Nieuwe imports (24 u): {imports}",
        f"Upgrades (24 u): {upgrades}",
        f"Grabs (24 u): {grabs}",
        f"In wachtrij: {_n(w.get('queue_total'))}",
        f"Ontbrekend: {_n(w.get('missing'))}",
        f"Cutoff niet gehaald: {_n(w.get('cutoff'))}",
        f"Vrije ruimte: {_n(w.get('free_gb'))} GB",
        f"Open health-problemen: {health_open}",
        f"Open waarschuwingen: {len(db.open_alerts())}",
        f"Stash-scènes: {_n(st.get('scenes_total'))}",
        f"Scènes zonder StashDB-ID: {_n(qa_counts.get('stash_without_stashdb'))}",
        f"Metadata-API: {'bereikbaar' if meta.get('ok') else 'onbereikbaar'}",
    ]
    return "\n".join(lines)


async def send_digest(ctx: Context) -> bool:
    text = build_digest(ctx)
    return await ctx.notifier.send("Companion – digest", text, "info", "digest", force=True)
