"""Collector: periodic snapshot of counts and statuses (no titles, no paths)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, cast

from companion.clients.metadata import metadata_reachable
from companion.context import Context

log = logging.getLogger(__name__)


def pick_free_gb(disks: list[dict[str, Any]], disk_path: str) -> float | None:
    """Free space in GB for the configured path, else the smallest free value."""
    chosen = [d for d in disks if disk_path and str(d.get("path", "")).startswith(disk_path)]
    pool = chosen or disks
    values = [float(d["freeSpace"]) for d in pool if d.get("freeSpace") is not None]
    return round(min(values) / 1e9, 1) if values else None


async def _whisparr(ctx: Context) -> dict[str, Any]:
    w = ctx.whisparr
    status, health, qstatus, missing, cutoff, disks, stats, queue = await asyncio.gather(
        w.system_status(),
        w.health(),
        w.queue_status(),
        w.wanted_missing_total(),
        w.wanted_cutoff_total(),
        w.diskspace(),
        w.statistics(),
        w.queue(),
        return_exceptions=True,
    )
    if isinstance(status, BaseException):
        return {"ok": False}
    status_d = cast(dict[str, Any], status)

    def val(x: Any, default: Any) -> Any:
        return default if isinstance(x, BaseException) else x

    health_l = val(health, [])
    qs = val(qstatus, {})
    return {
        "ok": True,
        "version": status_d.get("version"),
        "queue_total": qs.get("totalCount", qs.get("total")),
        "missing": val(missing, None),
        "cutoff": val(cutoff, None),
        "free_gb": pick_free_gb(val(disks, []), ctx.settings.disk_path),
        "disk_ok": not isinstance(disks, BaseException),
        "health": [
            {"type": str(h.get("type", "")).lower(), "source": str(h.get("source", ""))} for h in health_l
        ],
        "health_ok": not isinstance(health, BaseException),
        "statistics": val(stats, None),
        "queue_problems": _queue_problems(val(queue, None)),
        "queue_ok": not isinstance(queue, BaseException),
    }


PROBLEM_STATES = {"importpending", "importblocked", "failedpending"}
PROBLEM_STATUS = {"warning", "error"}


def _queue_problems(queue: list[dict[str, Any]] | None) -> list[str]:
    if not queue:
        return []
    out = []
    for rec in queue:
        status = str(rec.get("trackedDownloadStatus", "")).lower()
        state = str(rec.get("trackedDownloadState", "")).lower()
        if status in PROBLEM_STATUS or state in PROBLEM_STATES:
            out.append(str(rec.get("id")))
    return out


async def _stash(ctx: Context) -> dict[str, Any]:
    version, jobs, count = await asyncio.gather(
        ctx.stash.version(), ctx.stash.jobs(), ctx.stash.scene_count(), return_exceptions=True
    )
    if isinstance(version, BaseException):
        return {"ok": False}
    return {
        "ok": True,
        "version": version,
        "jobs": 0 if isinstance(jobs, BaseException) else len(jobs),
        "scenes_total": None if isinstance(count, BaseException) else count,
    }


async def _sab(ctx: Context) -> dict[str, Any]:
    assert ctx.sab is not None
    version, queue = await asyncio.gather(ctx.sab.version(), ctx.sab.queue(), return_exceptions=True)
    if isinstance(queue, BaseException):
        return {"ok": False}
    return {
        "ok": True,
        "version": None if isinstance(version, BaseException) else version,
        **queue,
    }


async def _prowlarr(ctx: Context) -> dict[str, Any]:
    assert ctx.prowlarr is not None
    version, issues, disabled = await asyncio.gather(
        ctx.prowlarr.version(),
        ctx.prowlarr.health_issues(),
        ctx.prowlarr.disabled_indexers(),
        return_exceptions=True,
    )
    if isinstance(version, BaseException):
        return {"ok": False}
    return {
        "ok": True,
        "version": version,
        "health_issues": None if isinstance(issues, BaseException) else issues,
        "disabled_indexers": None if isinstance(disabled, BaseException) else disabled,
    }


async def collect(ctx: Context) -> dict[str, Any]:
    async def nothing() -> None:
        return None

    w, s, meta_ok, sab, prowlarr = await asyncio.gather(
        _whisparr(ctx),
        _stash(ctx),
        metadata_reachable(ctx.settings.metadata_check_url),
        _sab(ctx) if ctx.sab else nothing(),
        _prowlarr(ctx) if ctx.prowlarr else nothing(),
    )
    db = ctx.db
    checks = [("whisparr", w["ok"]), ("stash", s["ok"]), ("metadata", meta_ok)]
    if sab is not None:
        checks.append(("sab", sab["ok"]))
    if prowlarr is not None:
        checks.append(("prowlarr", prowlarr["ok"]))
    for name, ok in checks:
        key = f"fail_{name}"
        db.kv_set(key, 0 if ok else int(db.kv_get(key, 0)) + 1)
    snap: dict[str, Any] = {
        "whisparr": w,
        "stash": s,
        "metadata": {"ok": meta_ok, "fails": db.kv_get("fail_metadata", 0)},
    }
    if sab is not None:
        snap["sab"] = sab
    if prowlarr is not None:
        snap["prowlarr"] = prowlarr
    db.add_snapshot(snap)
    db.purge_snapshots(ctx.settings.snapshot_retention_days)
    log.info("snapshot opgeslagen: whisparr=%s stash=%s metadata=%s", w["ok"], s["ok"], meta_ok)
    return snap
