"""Chain watchdog: detects stalls and problems; raises/resolves alerts."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from companion.context import Context
from companion.db import iso, parse_iso, utcnow
from companion.jobs.insights import forecast_disk
from companion.linking import map_path, movie_file_path

log = logging.getLogger(__name__)
Active = dict[str, tuple[str, str, str, str]]


def _add(active: Active, type_: str, level: str, subject: str, message: str) -> None:
    active[f"{type_}:{subject}"] = (type_, level, subject, message)


async def _stash_lag(ctx: Context, active: Active) -> bool:
    """Download events older than STASH_LAG_HOURS whose file is not in Stash."""
    s, db = ctx.settings, ctx.db
    now = utcnow()
    last = parse_iso(db.kv_get("stash_lag_checked"))
    if last and now - last < timedelta(minutes=60):
        # Keep previous findings active between hourly checks.
        for mid in db.kv_get("stash_lag_missing", []):
            _add(active, "not_in_stash", "warning", str(mid), "Een import staat niet in Stash")
        return True
    confirmed: set[int] = set(db.kv_get("stash_lag_ok", []))
    candidates = [
        e
        for e in db.downloads_between(now - timedelta(days=7), now - timedelta(hours=s.stash_lag_hours))
        if e["movie_id"] not in confirmed
    ]
    ids = sorted({int(e["movie_id"]) for e in candidates})[:50]
    missing: list[int] = []
    for mid in ids:
        movie = await ctx.whisparr.movie(mid)
        path = movie_file_path(movie)
        if not path:
            continue
        stash_path = map_path(path, s.path_map_whisparr, s.path_map_stash)
        if await ctx.stash.scene_exists_by_path(stash_path):
            confirmed.add(mid)
        else:
            missing.append(mid)
    db.kv_set("stash_lag_ok", sorted(confirmed)[-2000:])
    db.kv_set("stash_lag_missing", missing)
    db.kv_set("stash_lag_checked", iso(now))
    for mid in missing:
        _add(active, "not_in_stash", "warning", str(mid), "Een import staat niet in Stash")
    return True


async def run_watchdog(ctx: Context) -> Active:
    s, db = ctx.settings, ctx.db
    now = utcnow()
    snap = db.latest_snapshot() or {}
    w = snap.get("whisparr", {})
    st = snap.get("stash", {})
    active: Active = {}
    managed: set[str] = set()

    # Reachability (3 failed collector runs in a row).
    for name, label, type_ in (
        ("whisparr", "Whisparr", "whisparr_down"),
        ("stash", "Stash", "stash_down"),
    ):
        managed.add(type_)
        if int(db.kv_get(f"fail_{name}", 0)) >= 3:
            _add(active, type_, "critical", name, f"{label} is onbereikbaar (3 mislukte controles)")

    # Metadata API.
    managed.add("metadata")
    if int(db.kv_get("fail_metadata", 0)) >= s.metadata_fail_threshold:
        _add(active, "metadata", "critical", "api", "De metadata-API (api.whisparr.com) is onbereikbaar")

    # Stuck grabs (event table only; independent of upstream availability).
    managed.add("stuck_grab")
    for e in db.stuck_grabs(now - timedelta(hours=s.stuck_grab_hours)):
        subject = e["download_id"] or str(e["movie_id"])
        _add(active, "stuck_grab", "warning", str(subject), "Een grab is vastgelopen (geen import)")

    if w.get("ok"):
        if w.get("health_ok"):
            managed.add("health")
            for h in w.get("health", []):
                if h["type"] in {"warning", "error"}:
                    _add(
                        active,
                        "health",
                        "critical" if h["type"] == "error" else "warning",
                        h["source"] or "onbekend",
                        f"Health-probleem in Whisparr ({h['source'] or 'onbekend'})",
                    )
        if w.get("disk_ok") and w.get("free_gb") is not None:
            managed.add("disk")
            if w["free_gb"] < s.disk_free_min_gb:
                _add(
                    active,
                    "disk",
                    "critical",
                    "root",
                    f"Weinig schijfruimte: {w['free_gb']} GB vrij (minimum {s.disk_free_min_gb:g} GB)",
                )
        if w.get("queue_ok"):
            managed.add("queue_problem")
            first_seen: dict[str, str] = db.kv_get("queue_first_seen", {})
            current = set(w.get("queue_problems", []))
            first_seen = {k: v for k, v in first_seen.items() if k in current}
            for qid in current:
                first_seen.setdefault(qid, iso(now))
                since = parse_iso(first_seen[qid]) or now
                if now - since >= timedelta(hours=s.stuck_queue_hours):
                    _add(
                        active,
                        "queue_problem",
                        "warning",
                        qid,
                        "Een wachtrij-item zit al lang vast met een probleem",
                    )
            db.kv_set("queue_first_seen", first_seen)

    if w.get("ok") and st.get("ok"):
        try:
            managed.add("not_in_stash")
            await _stash_lag(ctx, active)
        except Exception as exc:  # one failing check must not stop the watchdog
            managed.discard("not_in_stash")
            log.warning("stash-lag controle mislukt: %s", type(exc).__name__)

    _extra_checks(ctx, snap, active, managed, now)
    await ctx.alerts.reconcile(active, managed)
    await _version_changes(ctx, w, st)
    return active


def _extra_checks(ctx: Context, snap: dict[str, Any], active: Active, managed: set[str], now: Any) -> None:
    s, db = ctx.settings, ctx.db
    # Silent webhook: Whisparr stopped sending events (connection may be broken).
    managed.add("webhook_silent")
    if s.webhook_silence_hours > 0:
        last = db.last_event_time()
        if last is not None and now - last > timedelta(hours=s.webhook_silence_hours):
            _add(
                active,
                "webhook_silent",
                "warning",
                "webhook",
                f"Er kwamen al {s.webhook_silence_hours:g} uur geen webhook-events binnen",
            )
    # Disk forecast.
    managed.add("disk_forecast")
    if s.disk_forecast_days > 0:
        fc = forecast_disk(db.snapshots_since(now - timedelta(days=7)))
        if fc["days_left"] is not None and fc["days_left"] < s.disk_forecast_days:
            _add(
                active,
                "disk_forecast",
                "warning",
                "root",
                f"Schijf loopt naar verwachting vol over {fc['days_left']:g} dagen",
            )
    # SABnzbd and Prowlarr (only when configured).
    for name, label, type_ in (("sab", "SABnzbd", "sab_down"), ("prowlarr", "Prowlarr", "prowlarr_down")):
        if name in snap:
            managed.add(type_)
            if int(db.kv_get(f"fail_{name}", 0)) >= 3:
                _add(active, type_, "critical", name, f"{label} is onbereikbaar (3 mislukte controles)")
    pr = snap.get("prowlarr") or {}
    if pr.get("ok"):
        managed.add("indexers")
        disabled = int(pr.get("disabled_indexers") or 0)
        issues = int(pr.get("health_issues") or 0)
        if disabled or issues:
            _add(
                active,
                "indexers",
                "warning",
                "prowlarr",
                f"Prowlarr: {disabled} indexer(s) uitgeschakeld, {issues} health-probleem(en)",
            )


async def _version_changes(ctx: Context, w: dict[str, Any], st: dict[str, Any]) -> None:
    for name, label, data in (("whisparr", "Whisparr", w), ("stash", "Stash", st)):
        version = data.get("version")
        if not version:
            continue
        key = f"version_{name}"
        old = ctx.db.kv_get(key)
        ctx.db.kv_set(key, version)
        if old and old != version:
            await ctx.notifier.send(
                "Companion",
                f"{label} bijgewerkt naar {version} – controleer de contracttest",
                "info",
                "version",
            )
