from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import respx

from companion.clients.prowlarr import ProwlarrClient
from companion.clients.sab import SabClient
from companion.context import Context
from companion.db import iso, utcnow
from companion.jobs.collector import collect
from companion.jobs.digest import build_digest
from companion.jobs.insights import (
    build_storage,
    daily_counts,
    forecast_disk,
    import_time_summary,
    import_times,
)
from companion.jobs.maintenance import list_backups, run_backup, run_maintenance
from companion.jobs.watchdog import run_watchdog
from tests.conftest import S, W

NOTIFY = "http://notify.test/hook"


def test_import_times_pair_by_download_id_then_movie() -> None:
    from companion.db import Database

    db = Database(":memory:")
    now = utcnow()
    db.add_event("Grab", 1, "D1", False, False, received_at=now - timedelta(hours=5))
    db.add_event("Download", 1, "D1", False, False, received_at=now - timedelta(hours=3))
    db.add_event("Grab", 2, None, False, False, received_at=now - timedelta(hours=10))
    db.add_event("Download", 2, None, False, False, received_at=now - timedelta(hours=8))
    db.add_event("Download", 3, "X", False, False, received_at=now - timedelta(hours=1))  # no grab
    times = import_times(db, now - timedelta(days=1))
    assert sorted(t["hours"] for t in times) == [2.0, 2.0]
    assert import_time_summary(times)["median"] == 2.0
    assert import_time_summary([])["count"] == 0
    counts = daily_counts(db, 3)
    assert len(counts) == 3 and sum(c["imports"] for c in counts) == 3


def hist(values: list[float], step_hours: float = 6) -> list[dict[str, Any]]:
    start = utcnow() - timedelta(hours=step_hours * len(values))
    return [
        {"taken_at": iso(start + timedelta(hours=step_hours * i)), "whisparr": {"free_gb": v}}
        for i, v in enumerate(values)
    ]


def test_forecast_shrinking_flat_and_sparse() -> None:
    fc = forecast_disk(hist([400, 380, 360, 340, 320, 300, 280, 260]))  # -80 GB/day
    assert fc["gb_per_day"] is not None and -85 < fc["gb_per_day"] < -75
    assert fc["days_left"] is not None and 2.5 < fc["days_left"] < 4
    assert forecast_disk(hist([300] * 8))["days_left"] is None
    assert forecast_disk(hist([300, 290]))["days_left"] is None
    assert forecast_disk(hist([100, 120, 140, 160, 180, 200]))["days_left"] is None  # growing


def test_storage_breakdown() -> None:
    movies = [
        {
            "id": 1,
            "studioTitle": "Studio A",
            "tags": [1],
            "sizeOnDisk": 4e9,
            "movieFile": {"path": "/data/media/whisparr/a.mkv"},
        },
        {
            "id": 2,
            "studioTitle": "Studio B",
            "tags": [],
            "sizeOnDisk": 1e9,
            "movieFile": {"path": "/data/media/whisparr/b.mkv"},
        },
        {"id": 3, "studioTitle": "Studio A", "tags": [1], "sizeOnDisk": 0},
    ]
    scenes = [{"id": "1", "rating100": 90, "files": [{"path": "/data/whisparr/a.mkv"}], "stash_ids": []}]
    out = build_storage(
        movies, scenes, [{"id": 1, "label": "bewaren"}], "/data/media/whisparr", "/data/whisparr"
    )
    assert out["studio"][0] == {"name": "Studio A", "count": 1, "gb": 4.0}
    assert {r["name"] for r in out["rating"]} == {"81–100", "Onbeoordeeld"}
    assert {r["name"] for r in out["tag"]} == {"bewaren", "(geen tag)"}


# ---- watchdog extras ----
def base_snap(ctx: Context, **extra: Any) -> None:
    w = {
        "ok": True,
        "version": "3",
        "health_ok": True,
        "health": [],
        "disk_ok": True,
        "free_gb": 500.0,
        "queue_ok": True,
        "queue_problems": [],
        "queue_total": 0,
    }
    ctx.db.add_snapshot(
        {"whisparr": w, "stash": {"ok": True, "version": "1"}, "metadata": {"ok": True}, **extra}
    )
    ctx.db.kv_set("stash_lag_checked", utcnow().isoformat())


def types(ctx: Context) -> set[str]:
    return {a["type"] for a in ctx.db.open_alerts()}


@respx.mock
async def test_webhook_silence_alert(ctx: Context) -> None:
    respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    ctx.settings.webhook_silence_hours = 24
    base_snap(ctx)
    await run_watchdog(ctx)
    assert types(ctx) == set()  # never any event: no alarm (not configured yet)
    ctx.db.add_event("Rename", 1, "a", False, False, received_at=utcnow() - timedelta(hours=30))
    await run_watchdog(ctx)
    assert types(ctx) == {"webhook_silent"}
    ctx.db.add_event("Test", None, None, False, False)
    await run_watchdog(ctx)
    assert types(ctx) == set()


@respx.mock
async def test_disk_forecast_alert(ctx: Context) -> None:
    respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    now = utcnow()
    for i in range(8):
        ctx.db.add_snapshot(
            {
                "whisparr": {"ok": True, "free_gb": 400 - 40 * i, "health_ok": True, "health": []},
                "stash": {"ok": True},
                "metadata": {"ok": True},
            },
            taken_at=now - timedelta(hours=6 * (8 - i)),
        )
    ctx.db.kv_set("stash_lag_checked", now.isoformat())
    await run_watchdog(ctx)
    assert "disk_forecast" in types(ctx)
    ctx.settings.disk_forecast_days = 0
    await run_watchdog(ctx)
    assert "disk_forecast" not in types(ctx)


@respx.mock
async def test_prowlarr_and_sab_alerts(ctx: Context) -> None:
    respx.post(NOTIFY).mock(return_value=httpx.Response(200))
    base_snap(
        ctx, prowlarr={"ok": True, "disabled_indexers": 2, "health_issues": 0}, sab={"ok": True, "slots": 1}
    )
    await run_watchdog(ctx)
    assert types(ctx) == {"indexers"}
    base_snap(ctx, prowlarr={"ok": True, "disabled_indexers": 0, "health_issues": 0}, sab={"ok": False})
    ctx.db.kv_set("fail_sab", 3)
    await run_watchdog(ctx)
    assert types(ctx) == {"sab_down"}


@respx.mock
async def test_sab_prowlarr_clients_and_collector(ctx: Context) -> None:
    ctx.settings.sabnzbd_url, ctx.settings.sabnzbd_api_key = "http://sab.test", "sabkey"
    ctx.settings.prowlarr_url, ctx.settings.prowlarr_api_key = "http://prowlarr.test", "pkey"
    ctx2 = Context.build(ctx.settings, ctx.db)
    sab = respx.get("http://sab.test/api").mock(
        side_effect=lambda req: httpx.Response(
            200,
            json={"version": "4.3"}
            if req.url.params["mode"] == "version"
            else {"queue": {"status": "Downloading", "noofslots": "3", "paused": False}},
        )
    )
    future = (utcnow() + timedelta(hours=1)).isoformat()
    respx.get("http://prowlarr.test/api/v1/system/status").mock(
        return_value=httpx.Response(200, json={"version": "1.2"})
    )
    respx.get("http://prowlarr.test/api/v1/health").mock(
        return_value=httpx.Response(200, json=[{"type": "warning"}, {"type": "notice"}])
    )
    respx.get("http://prowlarr.test/api/v1/indexerstatus").mock(
        return_value=httpx.Response(
            200, json=[{"disabledTill": future}, {"disabledTill": "2001-01-01T00:00:00Z"}]
        )
    )
    for path in (
        "system/status",
        "health",
        "queue/status",
        "wanted/missing",
        "wanted/cutoff",
        "diskspace",
        "statistics",
        "queue",
    ):
        respx.get(f"{W}/api/v3/{path}").mock(side_effect=httpx.ConnectError("x"))
    respx.post(f"{S}/graphql").mock(side_effect=httpx.ConnectError("x"))
    respx.get("http://meta.test/v4/").mock(return_value=httpx.Response(200))
    snap = await collect(ctx2)
    assert snap["sab"] == {"ok": True, "version": "4.3", "status": "Downloading", "slots": 3, "paused": False}
    assert snap["prowlarr"]["disabled_indexers"] == 1 and snap["prowlarr"]["health_issues"] == 1
    assert sab.calls[0].request.url.params["apikey"] == "sabkey"
    assert await SabClient("http://sab.test", "k", 0).version() == "4.3"
    assert await ProwlarrClient("http://prowlarr.test", "k", 0).disabled_indexers() == 1


def test_digest_sections_and_weekly(ctx: Context) -> None:
    base_snap(ctx, sab={"ok": True, "slots": 2, "paused": True})
    ctx.settings.digest_sections = "imports,sab,avg_import_time"
    text = build_digest(ctx, days=7)
    assert text.splitlines()[0] == "Wekelijkse samenvatting"
    assert "Nieuwe imports (7 d): 0" in text and "SABnzbd: 2 in wachtrij (gepauzeerd)" in text
    assert "Tijd grab → import" in text and "Vrije ruimte" not in text
    ctx.settings.digest_sections = "all"
    assert "Vrije ruimte" in build_digest(ctx)


async def test_backup_and_cleanup(ctx: Context, tmp_path: Path) -> None:
    ctx.settings.backup_keep = 2
    ctx.db.kv_set("x", 1)
    ctx.db.add_event("Grab", 1, "a", False, False, received_at=utcnow() - timedelta(days=200))
    ctx.db.add_event("Grab", 2, "b", False, False)
    for i in range(3):
        (tmp_path / "backups").mkdir(exist_ok=True)
        (tmp_path / "backups" / f"companion-2020010{i}-000000.db").write_bytes(b"x")
    name = await run_backup(ctx)
    assert name in {p.name for p in list_backups(ctx)} and len(list_backups(ctx)) == 2
    await run_maintenance(ctx)
    assert len(ctx.db.list_events()) == 1
    import sqlite3

    con = sqlite3.connect(str(tmp_path / "backups" / name))
    assert con.execute("SELECT value FROM kv WHERE key='x'").fetchone()[0] == "1"
    con.close()
