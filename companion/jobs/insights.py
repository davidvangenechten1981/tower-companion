"""Derived insights: import times, daily counts, disk forecast, storage breakdown."""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from companion.db import Database, parse_iso, utcnow
from companion.linking import Linker


def import_times(db: Database, since: datetime) -> list[dict[str, Any]]:
    """Hours between a Grab and the matching Download (by download id, else movie id)."""
    events = db.events_since(since - timedelta(days=2), ("Grab", "Download"))
    grabs_dl: dict[str, datetime] = {}
    grabs_movie: dict[int, datetime] = {}
    out: list[dict[str, Any]] = []
    for e in events:
        at = parse_iso(e["received_at"])
        if at is None:
            continue
        if e["event_type"] == "Grab":
            if e["download_id"]:
                grabs_dl[e["download_id"]] = at
            if e["movie_id"] is not None:
                grabs_movie[e["movie_id"]] = at
            continue
        if at < since:
            continue
        start = grabs_dl.pop(e["download_id"], None) if e["download_id"] else None
        if start is None and e["movie_id"] is not None:
            start = grabs_movie.get(e["movie_id"])
        if start is not None and start <= at:
            out.append(
                {
                    "movie_id": e["movie_id"],
                    "download_id": e["download_id"],
                    "hours": round((at - start).total_seconds() / 3600, 2),
                }
            )
    return out


def import_time_summary(times: list[dict[str, Any]]) -> dict[str, float | int | None]:
    hours = [t["hours"] for t in times]
    if not hours:
        return {"count": 0, "median": None, "mean": None, "max": None}
    return {
        "count": len(hours),
        "median": round(statistics.median(hours), 2),
        "mean": round(statistics.fmean(hours), 2),
        "max": round(max(hours), 2),
    }


def daily_counts(db: Database, days: int = 14) -> list[dict[str, Any]]:
    now = utcnow()
    since = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    buckets: dict[str, dict[str, int]] = {}
    for i in range(days):
        day = (since + timedelta(days=i)).strftime("%Y-%m-%d")
        buckets[day] = {"grabs": 0, "imports": 0}
    for e in db.events_since(since, ("Grab", "Download")):
        day = str(e["received_at"])[:10]
        if day in buckets:
            buckets[day]["grabs" if e["event_type"] == "Grab" else "imports"] += 1
    return [{"day": d, **v} for d, v in buckets.items()]


def forecast_disk(history: list[dict[str, Any]]) -> dict[str, float | None]:
    """Linear fit of free space over time. days_left is None when not shrinking or too little data."""
    pts: list[tuple[float, float]] = []
    for h in history:
        at = parse_iso(h.get("taken_at"))
        free = (h.get("whisparr") or {}).get("free_gb")
        if at is not None and free is not None:
            pts.append((at.timestamp() / 86400.0, float(free)))
    if len(pts) < 6 or pts[-1][0] - pts[0][0] < 0.5:
        return {"free_gb": pts[-1][1] if pts else None, "gb_per_day": None, "days_left": None}
    n = len(pts)
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n
    denom = sum((p[0] - mx) ** 2 for p in pts)
    if denom == 0:
        return {"free_gb": pts[-1][1], "gb_per_day": None, "days_left": None}
    slope = sum((p[0] - mx) * (p[1] - my) for p in pts) / denom
    free_now = pts[-1][1]
    days_left = free_now / -slope if slope < -0.01 else None
    return {
        "free_gb": free_now,
        "gb_per_day": round(slope, 2),
        "days_left": round(days_left, 1) if days_left is not None else None,
    }


RATING_BUCKETS = [
    ("Onbeoordeeld", None, None),
    ("1–20", 1, 20),
    ("21–40", 21, 40),
    ("41–60", 41, 60),
    ("61–80", 61, 80),
    ("81–100", 81, 100),
]


def _bucket(rating: int | None) -> str:
    if rating is None or rating <= 0:
        return "Onbeoordeeld"
    for label, lo, hi in RATING_BUCKETS[1:]:
        if lo is not None and hi is not None and lo <= rating <= hi:
            return label
    return "Onbeoordeeld"


def build_storage(
    movies: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    tags: list[dict[str, Any]],
    map_whisparr: str,
    map_stash: str,
) -> dict[str, list[dict[str, Any]]]:
    """Disk usage grouped by studio, tag and rating bucket (GB, item count)."""
    label = {t.get("id"): str(t.get("label", "")) for t in tags}
    linker = Linker(scenes, map_whisparr, map_stash)
    groups: dict[str, dict[str, list[float]]] = {
        "studio": defaultdict(lambda: [0, 0.0]),
        "tag": defaultdict(lambda: [0, 0.0]),
        "rating": defaultdict(lambda: [0, 0.0]),
    }
    for m in movies:
        size = float(m.get("sizeOnDisk") or 0) / 1e9
        if size <= 0:
            continue
        scene = linker.link(m).scene
        studio = m.get("studioTitle") or ((scene or {}).get("studio") or {}).get("name") or "Onbekend"
        rating = (scene or {}).get("rating100")
        keys = [("studio", str(studio)), ("rating", _bucket(rating))]
        keys += [("tag", label.get(t, "?")) for t in m.get("tags") or []] or [("tag", "(geen tag)")]
        for kind, key in keys:
            groups[kind][key][0] += 1
            groups[kind][key][1] += size
    return {
        kind: sorted(
            ({"name": k, "count": int(v[0]), "gb": round(v[1], 1)} for k, v in data.items()),
            key=lambda r: -r["gb"],
        )
        for kind, data in groups.items()
    }
