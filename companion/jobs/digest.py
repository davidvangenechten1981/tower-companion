"""Digest (daily/weekly): counts only, sections selectable via DIGEST_SECTIONS."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from companion.context import Context
from companion.db import utcnow
from companion.jobs.insights import forecast_disk, import_time_summary, import_times

SECTION_ORDER = [
    "imports",
    "upgrades",
    "grabs",
    "queue",
    "missing",
    "cutoff",
    "disk",
    "health",
    "alerts",
    "scenes",
    "no_stashdb",
    "metadata",
    "avg_import_time",
    "forecast",
    "sab",
    "prowlarr",
]


def _n(v: Any) -> str:
    return "onbekend" if v is None else str(v)


def build_digest(ctx: Context, qa_counts: dict[str, int] | None = None, days: int = 1) -> str:
    db = ctx.db
    window = "24 u" if days == 1 else f"{days} d"
    since = utcnow() - timedelta(days=days)
    snap = db.latest_snapshot() or {}
    w, st, meta = snap.get("whisparr", {}), snap.get("stash", {}), snap.get("metadata", {})
    qa_counts = qa_counts or db.kv_get("qa_counts", {})
    chosen = ctx.settings.digest_section_set
    if "all" in chosen:
        chosen = set(SECTION_ORDER)

    def lines() -> dict[str, str]:
        health_open = len([h for h in w.get("health", []) if h.get("type") in {"warning", "error"}])
        out = {
            "imports": (
                f"Nieuwe imports ({window}): {db.count_events_since('Download', since, upgrade=False)}"
            ),
            "upgrades": f"Upgrades ({window}): {db.count_events_since('Download', since, upgrade=True)}",
            "grabs": f"Grabs ({window}): {db.count_events_since('Grab', since)}",
            "queue": f"In wachtrij: {_n(w.get('queue_total'))}",
            "missing": f"Ontbrekend: {_n(w.get('missing'))}",
            "cutoff": f"Cutoff niet gehaald: {_n(w.get('cutoff'))}",
            "disk": f"Vrije ruimte: {_n(w.get('free_gb'))} GB",
            "health": f"Open health-problemen: {health_open}",
            "alerts": f"Open waarschuwingen: {len(db.open_alerts())}",
            "scenes": f"Stash-scènes: {_n(st.get('scenes_total'))}",
            "no_stashdb": f"Scènes zonder StashDB-ID: {_n(qa_counts.get('stash_without_stashdb'))}",
            "metadata": f"Metadata-API: {'bereikbaar' if meta.get('ok') else 'onbereikbaar'}",
        }
        if "avg_import_time" in chosen:
            summ = import_time_summary(import_times(db, since))
            out["avg_import_time"] = (
                f"Tijd grab → import: mediaan {_n(summ['median'])} u over {summ['count']} import(s)"
            )
        if "forecast" in chosen:
            fc = forecast_disk(db.snapshots_since(utcnow() - timedelta(days=7)))
            out["forecast"] = (
                f"Schijf vol over: {fc['days_left']:g} dagen"
                if fc["days_left"]
                else "Schijf vol over: niet van toepassing"
            )
        if "sab" in snap:
            s = snap["sab"]
            out["sab"] = (
                f"SABnzbd: {s.get('slots', 0)} in wachtrij" + (" (gepauzeerd)" if s.get("paused") else "")
                if s.get("ok")
                else "SABnzbd: onbereikbaar"
            )
        if "prowlarr" in snap:
            p = snap["prowlarr"]
            out["prowlarr"] = (
                f"Prowlarr: {_n(p.get('disabled_indexers'))} indexer(s) uitgeschakeld"
                if p.get("ok")
                else "Prowlarr: onbereikbaar"
            )
        return out

    avail = lines()
    title = "Dagelijkse samenvatting" if days == 1 else "Wekelijkse samenvatting"
    body = [avail[k] for k in SECTION_ORDER if k in chosen and k in avail]
    return "\n".join([title, *body])


async def send_digest(ctx: Context) -> bool:
    return await ctx.notifier.send("Companion – digest", build_digest(ctx), "info", "digest", force=True)


async def send_weekly_digest(ctx: Context) -> bool:
    return await ctx.notifier.send(
        "Companion – weekoverzicht", build_digest(ctx, days=7), "info", "digest", force=True
    )
