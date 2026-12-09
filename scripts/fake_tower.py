"""Fake Tower for local end-to-end tests. Synthetic data only; never talks to real systems.

Serves fake Whisparr (/whisparr), Stash (/stash), SABnzbd (/sab), Prowlarr (/prowlarr),
a metadata API (/meta) and a notification receiver (/notify) on one port, plus
/control endpoints to change scenarios and inspect recorded write calls.

    python scripts/fake_tower.py [port]
"""

from __future__ import annotations

import copy
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import uvicorn
from fastapi import FastAPI, Request, Response

app = FastAPI()


def iso(days_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(days=days_ago)).isoformat()


def fresh_state() -> dict[str, Any]:
    movies = []
    scenes = []
    for i in range(1, 13):
        studio = "Studio A" if i % 2 else "Studio B"
        movies.append(
            {
                "id": i,
                "title": f"Test Scene {i:03d}",
                "itemType": "scene",
                "studioTitle": studio,
                "monitored": True,
                "added": iso(400 if i <= 8 else 5),
                "tags": [1] if i == 1 else [],
                "hasFile": True,
                "sizeOnDisk": 2_000_000_000 + i * 100_000_000,
                "stashId": f"sid-{i:03d}" if i not in (5, 6) else None,
                "movieFile": {"path": f"/data/media/whisparr/{studio}/s{i:03d}.mkv"},
            }
        )
        scenes.append(
            {
                "id": str(i),
                "rating100": 90 if i == 2 else (10 if i == 3 else None),
                "play_count": 3 if i in (2, 4) else 0,
                "o_counter": 0,
                "created_at": iso(300),
                "last_played_at": iso(10) if i in (2, 4) else None,
                "studio": {"name": studio},
                "performers": [{"name": "Performer A"}],
                "files": [
                    {
                        "path": f"/data/whisparr/{studio}/s{i:03d}.mkv",
                        "width": 1920,
                        "height": 1080 if i % 3 else 480,
                        "video_codec": "h264",
                        "size": 2_000_000_000,
                    }
                ],
                "stash_ids": [{"endpoint": "https://stashdb.org/graphql", "stash_id": f"sid-{i:03d}"}]
                if i != 7
                else [],
            }
        )
    # Differences for the QA reports:
    movies[8]["movieFile"]["path"] = "/data/media/whisparr/Studio A/not-in-stash.mkv"  # movie 9
    scenes.append(
        {
            "id": "99",
            "rating100": None,
            "play_count": 0,
            "o_counter": 0,
            "created_at": iso(1),
            "last_played_at": None,
            "studio": None,
            "performers": [],
            "files": [
                {
                    "path": "/data/whisparr/Studio A/only-in-stash.mkv",
                    "height": 720,
                    "video_codec": "h264",
                    "width": 1280,
                    "size": 1,
                }
            ],
            "stash_ids": [],
        }
    )
    return {
        "movies": movies,
        "scenes": scenes,
        "tags": [{"id": 1, "label": "bewaren"}],
        "queue": [{"id": 501, "trackedDownloadStatus": "warning", "trackedDownloadState": "importPending"}],
        "health": [{"type": "warning", "source": "IndexerCheck", "message": "x"}],
        "free_gb": 80.0,
        "version": "3.0.0-fake",
        "stash_version": "0.27.0-fake",
        "scenario": {
            "whisparr_down": False,
            "stash_down": False,
            "metadata_down": False,
            "notify_fail": False,
            "missing_field": "",
            "sab_down": False,
            "prowlarr_disabled": 1,
        },
        "writes": [],
        "notifications": [],
    }


S = fresh_state()


def down(flag: str) -> Response | None:
    return Response("down", status_code=503) if S["scenario"][flag] else None


@app.post("/control/reset")
def reset() -> dict[str, str]:
    S.clear()
    S.update(fresh_state())
    return {"ok": "reset"}


@app.post("/control/set")
async def control_set(request: Request) -> dict[str, Any]:
    body = await request.json()
    for k, v in body.items():
        if k in S["scenario"]:
            S["scenario"][k] = v
        else:
            S[k] = v
    return {"ok": True}


@app.get("/control/log")
def control_log() -> dict[str, Any]:
    return {"writes": S["writes"], "notifications": S["notifications"]}


# ---------------- Whisparr ----------------
W = "/whisparr/api/v3"


@app.get(W + "/system/status")
def w_status() -> Any:
    return down("whisparr_down") or {"version": S["version"]}


@app.get(W + "/health")
def w_health() -> Any:
    return down("whisparr_down") or S["health"]


@app.get(W + "/queue/status")
def w_qstatus() -> Any:
    return down("whisparr_down") or {"totalCount": len(S["queue"])}


@app.get(W + "/queue")
def w_queue() -> Any:
    return down("whisparr_down") or {"records": S["queue"]}


@app.get(W + "/wanted/missing")
def w_missing() -> Any:
    return down("whisparr_down") or {"totalRecords": 4, "records": []}


@app.get(W + "/wanted/cutoff")
def w_cutoff() -> Any:
    return down("whisparr_down") or {"totalRecords": 2, "records": []}


@app.get(W + "/diskspace")
def w_disk() -> Any:
    return down("whisparr_down") or [
        {"path": "/data", "freeSpace": int(S["free_gb"] * 1e9), "totalSpace": 4_000_000_000_000}
    ]


@app.get(W + "/statistics")
def w_stats() -> Response:
    return Response(status_code=404)


@app.get(W + "/movie")
def w_movies() -> Any:
    return down("whisparr_down") or S["movies"]


@app.get(W + "/movie/{movie_id}")
def w_movie(movie_id: int) -> Any:
    for m in S["movies"]:
        if m["id"] == movie_id:
            return m
    return Response(status_code=404)


@app.put(W + "/movie/editor")
async def w_editor(request: Request) -> Any:
    body = await request.json()
    S["writes"].append({"method": "PUT", "path": "/movie/editor", "body": body})
    for m in S["movies"]:
        if m["id"] in body.get("movieIds", []):
            if "monitored" in body:
                m["monitored"] = body["monitored"]
            for t in body.get("tags", []):
                if body.get("applyTags") == "add" and t not in m["tags"]:
                    m["tags"].append(t)
                if body.get("applyTags") == "remove" and t in m["tags"]:
                    m["tags"].remove(t)
    return Response(status_code=202)


@app.delete(W + "/movie/{movie_id}")
def w_delete(movie_id: int, request: Request) -> Any:
    S["writes"].append(
        {"method": "DELETE", "path": f"/movie/{movie_id}", "query": dict(request.query_params)}
    )
    S["movies"] = [m for m in S["movies"] if m["id"] != movie_id]
    return Response(status_code=200)


@app.get(W + "/tag")
def w_tags() -> Any:
    return S["tags"]


@app.post(W + "/tag")
async def w_tag_create(request: Request) -> Any:
    body = await request.json()
    S["writes"].append({"method": "POST", "path": "/tag", "body": body})
    tag = {"id": max([t["id"] for t in S["tags"]] + [0]) + 1, "label": body["label"]}
    S["tags"].append(tag)
    return tag


# ---------------- Stash ----------------
@app.post("/stash/graphql")
async def stash(request: Request) -> Any:
    if S["scenario"]["stash_down"]:
        return Response("down", status_code=503)
    body = await request.json()
    q: str = body["query"]
    v = body.get("variables") or {}
    missing = S["scenario"]["missing_field"]
    if missing and missing in q:
        return {"errors": [{"message": f'Cannot query field "{missing}" on type "Scene".'}]}
    if "version" in q and "findScenes" not in q:
        return {"data": {"version": {"version": S["stash_version"]}}}
    if "jobQueue" in q:
        return {"data": {"jobQueue": []}}
    if "scene_filter" in q:
        hit = any(f["path"] == v["p"] for s in S["scenes"] for f in s["files"])
        return {"data": {"findScenes": {"count": 1 if hit else 0}}}
    if "$page" in q:
        page, per = v["page"], v["per"]
        chunk = copy.deepcopy(S["scenes"][(page - 1) * per : page * per])
        if "studio{" not in q.replace(" ", ""):
            for s in chunk:
                s.pop("studio", None)
                s.pop("performers", None)
        return {"data": {"findScenes": {"count": len(S["scenes"]), "scenes": chunk}}}
    # count-only and field-probe queries
    return {"data": {"findScenes": {"count": len(S["scenes"]), "scenes": []}}}


# ---------------- SABnzbd / Prowlarr ----------------
@app.get("/sab/api")
def sab(mode: str) -> Any:
    if S["scenario"]["sab_down"]:
        return Response("down", status_code=503)
    if mode == "version":
        return {"version": "4.3.0-fake"}
    return {"queue": {"status": "Downloading", "noofslots": "2", "paused": False}}


@app.get("/prowlarr/api/v1/system/status")
def pr_status() -> dict[str, str]:
    return {"version": "1.0-fake"}


@app.get("/prowlarr/api/v1/health")
def pr_health() -> list[dict[str, str]]:
    return []


@app.get("/prowlarr/api/v1/indexerstatus")
def pr_idx() -> list[dict[str, str]]:
    n = int(S["scenario"]["prowlarr_disabled"])
    return [{"disabledTill": (datetime.now(UTC) + timedelta(hours=2)).isoformat()} for _ in range(n)]


# ---------------- metadata + notifications ----------------
@app.get("/meta/")
def meta() -> Response:
    return Response(status_code=503 if S["scenario"]["metadata_down"] else 200)


@app.post("/notify/hook")
async def notify(request: Request) -> Response:
    if S["scenario"]["notify_fail"]:
        return Response(status_code=500)
    S["notifications"].append(await request.json())
    return Response(status_code=200)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 9100
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
