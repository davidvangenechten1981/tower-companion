from __future__ import annotations

import httpx
import respx

from companion.context import Context
from companion.jobs.collector import collect, pick_free_gb
from tests.conftest import S, W


def mock_all(down: bool = False) -> None:
    if down:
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
        return
    respx.get(f"{W}/api/v3/system/status").mock(return_value=httpx.Response(200, json={"version": "3.0.1"}))
    respx.get(f"{W}/api/v3/health").mock(
        return_value=httpx.Response(200, json=[{"type": "warning", "source": "X"}])
    )
    respx.get(f"{W}/api/v3/queue/status").mock(return_value=httpx.Response(200, json={"totalCount": 3}))
    respx.get(f"{W}/api/v3/wanted/missing").mock(return_value=httpx.Response(200, json={"totalRecords": 9}))
    respx.get(f"{W}/api/v3/wanted/cutoff").mock(return_value=httpx.Response(200, json={"totalRecords": 2}))
    respx.get(f"{W}/api/v3/diskspace").mock(
        return_value=httpx.Response(200, json=[{"path": "/data", "freeSpace": 250_000_000_000}])
    )
    respx.get(f"{W}/api/v3/statistics").mock(return_value=httpx.Response(404))
    respx.get(f"{W}/api/v3/queue").mock(
        return_value=httpx.Response(200, json={"records": [{"id": 1, "trackedDownloadStatus": "warning"}]})
    )


@respx.mock
async def test_collect_snapshot_has_only_counts(ctx: Context) -> None:
    mock_all()
    respx.post(f"{S}/graphql").mock(
        side_effect=lambda req: httpx.Response(
            200,
            json={"data": {"version": {"version": "0.27"}, "jobQueue": [], "findScenes": {"count": 12}}},
        )
    )
    respx.get("http://meta.test/v4/").mock(return_value=httpx.Response(200))
    snap = await collect(ctx)
    assert snap["whisparr"]["queue_total"] == 3 and snap["whisparr"]["missing"] == 9
    assert snap["whisparr"]["free_gb"] == 250.0 and snap["whisparr"]["queue_problems"] == ["1"]
    assert snap["stash"]["scenes_total"] == 12 and snap["metadata"]["ok"]
    assert ctx.db.latest_snapshot() is not None


@respx.mock
async def test_one_failing_source_does_not_block_others(ctx: Context) -> None:
    mock_all(down=True)
    respx.post(f"{S}/graphql").mock(
        return_value=httpx.Response(
            200, json={"data": {"version": {"version": "0.27"}, "jobQueue": [], "findScenes": {"count": 1}}}
        )
    )
    respx.get("http://meta.test/v4/").mock(side_effect=httpx.ConnectError("x"))
    snap = await collect(ctx)
    assert snap["whisparr"]["ok"] is False and snap["stash"]["ok"] is True
    assert snap["metadata"]["ok"] is False
    assert ctx.db.kv_get("fail_whisparr") == 1 and ctx.db.kv_get("fail_stash") == 0
    await collect(ctx)
    assert ctx.db.kv_get("fail_whisparr") == 2 and ctx.db.kv_get("fail_metadata") == 2


def test_pick_free_gb() -> None:
    disks = [{"path": "/a", "freeSpace": 5e11}, {"path": "/data/media", "freeSpace": 1e11}]
    assert pick_free_gb(disks, "/data/media") == 100.0
    assert pick_free_gb(disks, "") == 100.0
    assert pick_free_gb([], "") is None
