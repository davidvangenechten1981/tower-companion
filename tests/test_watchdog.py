from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import respx

from companion.context import Context
from companion.db import utcnow
from companion.jobs.digest import build_digest
from companion.jobs.watchdog import run_watchdog
from tests.conftest import S, W

NOTIFY = "http://notify.test/hook"


def snap(ctx: Context, **w: Any) -> None:
    base = {
        "ok": True,
        "version": "3.0.0",
        "health_ok": True,
        "health": [],
        "disk_ok": True,
        "free_gb": 500.0,
        "queue_ok": True,
        "queue_problems": [],
        "queue_total": 0,
    }
    ctx.db.add_snapshot(
        {"whisparr": base | w, "stash": {"ok": True, "version": "0.27"}, "metadata": {"ok": True}}
    )


def types(ctx: Context) -> set[str]:
    return {a["type"] for a in ctx.db.open_alerts()}


@respx.mock
async def test_stuck_grab_triggers_and_resolves(ctx: Context) -> None:
    hook = respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    old = utcnow() - timedelta(hours=7)
    ctx.db.add_event("Grab", 5, "DL9", False, False, received_at=old)
    snap(ctx)
    ctx.db.kv_set("stash_lag_checked", utcnow().isoformat())
    await run_watchdog(ctx)
    assert types(ctx) == {"stuck_grab"} and hook.call_count == 1
    await run_watchdog(ctx)  # cooldown: no second notification
    assert hook.call_count == 1
    ctx.db.add_event("Download", 5, "DL9", False, False)
    await run_watchdog(ctx)
    assert types(ctx) == set() and hook.call_count == 2
    assert b"Opgelost" in hook.calls[1].request.content


@respx.mock
async def test_young_grab_is_fine(ctx: Context) -> None:
    respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    ctx.db.add_event("Grab", 5, "DL9", False, False, received_at=utcnow() - timedelta(hours=1))
    snap(ctx)
    ctx.db.kv_set("stash_lag_checked", utcnow().isoformat())
    await run_watchdog(ctx)
    assert types(ctx) == set()


@respx.mock
async def test_health_and_disk_trigger_and_resolve(ctx: Context) -> None:
    respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    ctx.db.kv_set("stash_lag_checked", utcnow().isoformat())
    snap(
        ctx,
        health=[{"type": "warning", "source": "IndexerCheck"}, {"type": "notice", "source": "X"}],
        free_gb=20.0,
    )
    await run_watchdog(ctx)
    assert types(ctx) == {"health", "disk"}
    snap(ctx)
    await run_watchdog(ctx)
    assert types(ctx) == set()
    assert len(ctx.db.resolved_alerts()) == 2


@respx.mock
async def test_queue_problem_only_after_threshold(ctx: Context) -> None:
    respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    ctx.db.kv_set("stash_lag_checked", utcnow().isoformat())
    snap(ctx, queue_problems=["11"])
    await run_watchdog(ctx)
    assert types(ctx) == set()  # first seen just now
    ctx.db.kv_set("queue_first_seen", {"11": (utcnow() - timedelta(hours=3)).isoformat()})
    await run_watchdog(ctx)
    assert types(ctx) == {"queue_problem"}
    snap(ctx)
    await run_watchdog(ctx)
    assert types(ctx) == set()


@respx.mock
async def test_metadata_and_unreachable_thresholds(ctx: Context) -> None:
    respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    ctx.db.kv_set("stash_lag_checked", utcnow().isoformat())
    snap(ctx)
    ctx.db.kv_set("fail_metadata", 2)
    ctx.db.kv_set("fail_whisparr", 3)
    await run_watchdog(ctx)
    assert types(ctx) == {"whisparr_down"}
    ctx.db.kv_set("fail_metadata", 3)
    ctx.db.kv_set("fail_whisparr", 0)
    await run_watchdog(ctx)
    assert types(ctx) == {"metadata"}
    ctx.db.kv_set("fail_metadata", 0)
    await run_watchdog(ctx)
    assert types(ctx) == set()


@respx.mock
async def test_import_not_in_stash(ctx: Context) -> None:
    respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    ctx.db.add_event("Download", 1, "D1", False, False, received_at=utcnow() - timedelta(hours=3))
    respx.get(f"{W}/api/v3/movie/1").mock(
        return_value=httpx.Response(
            200, json={"id": 1, "movieFile": {"path": "/data/media/whisparr/a/b.mkv"}}
        )
    )
    stash = respx.post(f"{S}/graphql").mock(
        return_value=httpx.Response(200, json={"data": {"findScenes": {"count": 0}}})
    )
    snap(ctx)
    await run_watchdog(ctx)
    assert types(ctx) == {"not_in_stash"}
    assert b"/data/whisparr/a/b.mkv" in stash.calls[0].request.content  # path mapping applied
    # Now it appears in Stash; force the hourly re-check.
    stash.mock(return_value=httpx.Response(200, json={"data": {"findScenes": {"count": 1}}}))
    ctx.db.kv_set("stash_lag_checked", (utcnow() - timedelta(hours=2)).isoformat())
    await run_watchdog(ctx)
    assert types(ctx) == set()


@respx.mock
async def test_version_change_info(ctx: Context) -> None:
    hook = respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    ctx.db.kv_set("stash_lag_checked", utcnow().isoformat())
    snap(ctx, version="3.0.0")
    await run_watchdog(ctx)
    assert hook.call_count == 0
    snap(ctx, version="3.1.0")
    await run_watchdog(ctx)
    assert hook.call_count == 1 and b"3.1.0" in hook.calls[0].request.content


def test_digest_counts_only(ctx: Context) -> None:
    ctx.db.add_event("Download", 1, "a", True, False)
    ctx.db.add_event("Download", 2, "b", True, True)
    ctx.db.add_event("Grab", 3, "c", True, False)
    snap(ctx, queue_total=4, missing=10, cutoff=2, free_gb=321.5)
    text = build_digest(ctx, {"stash_without_stashdb": 6})
    for line in (
        "Nieuwe imports (24 u): 1",
        "Upgrades (24 u): 1",
        "Grabs (24 u): 1",
        "In wachtrij: 4",
        "Ontbrekend: 10",
        "Cutoff niet gehaald: 2",
        "Vrije ruimte: 321.5 GB",
        "Scènes zonder StashDB-ID: 6",
        "Metadata-API: bereikbaar",
    ):
        assert line in text
