"""Match-QA: differences between Whisparr and Stash."""

from __future__ import annotations

import csv
import io
from typing import Any

from companion.clients.whisparr import is_scene
from companion.context import Context
from companion.linking import Linker, norm, stashdb_id

REPORTS = {
    "whisparr_without_stashid": "Whisparr-items met bestand maar zonder StashDB-koppeling",
    "stash_without_stashdb": "Stash-scènes zonder StashDB-ID",
    "whisparr_not_in_stash": "Bestanden in Whisparr die niet in Stash staan",
    "stash_not_in_whisparr": "Bestanden in Stash (Whisparr-map) die niet in Whisparr staan",
    "id_mismatch": "Whisparr-stashId en Stash-stash_id verschillen",
    "duplicate_stash_id": "Duplicaten: zelfde StashDB-ID bij meerdere scènes of items",
}


def build_qa(
    movies: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    map_whisparr: str,
    map_stash: str,
) -> dict[str, list[dict[str, str]]]:
    linker = Linker(scenes, map_whisparr, map_stash)
    out: dict[str, list[dict[str, str]]] = {k: [] for k in REPORTS}
    whisparr_stash_paths: set[str] = set()
    for m in movies:
        if not is_scene(m) or not m.get("hasFile", bool(m.get("movieFile"))):
            continue
        sp = linker.stash_path_for(m)
        if sp:
            whisparr_stash_paths.add(sp)
        row = {"id": str(m.get("id")), "title": str(m.get("title", "")), "path": sp or ""}
        if not m.get("stashId"):
            out["whisparr_without_stashid"].append(row)
        link = linker.link(m)
        if link.scene is None:
            out["whisparr_not_in_stash"].append(row)
        elif m.get("stashId"):
            sid = stashdb_id(link.scene)
            if sid and sid != str(m["stashId"]):
                out["id_mismatch"].append({**row, "whisparr_stash_id": str(m["stashId"]), "stash_id": sid})
    dup_scenes: dict[str, list[dict[str, Any]]] = {}
    for sc in scenes:
        sid = stashdb_id(sc)
        if sid:
            dup_scenes.setdefault(sid, []).append(sc)
    dup_movies: dict[str, list[dict[str, Any]]] = {}
    for m in movies:
        if is_scene(m) and m.get("stashId") and m.get("hasFile", bool(m.get("movieFile"))):
            dup_movies.setdefault(str(m["stashId"]), []).append(m)
    for sid in sorted(set(dup_scenes) | set(dup_movies)):
        n_scenes, n_movies = len(dup_scenes.get(sid, [])), len(dup_movies.get(sid, []))
        if n_scenes > 1 or n_movies > 1:
            paths = [
                norm(str((f or {}).get("path", "")))
                for s in dup_scenes.get(sid, [])
                for f in s.get("files") or []
            ]
            out["duplicate_stash_id"].append(
                {
                    "id": sid,
                    "title": f"{n_scenes} Stash-scène(s), {n_movies} Whisparr-item(s)",
                    "path": " | ".join(paths)[:300],
                }
            )
    prefix = norm(map_stash)
    for sc in scenes:
        if stashdb_id(sc) is None:
            files = sc.get("files") or [{}]
            out["stash_without_stashdb"].append(
                {"id": str(sc.get("id")), "title": "", "path": norm(str(files[0].get("path", "")))}
            )
        for f in sc.get("files") or []:
            p = norm(str(f.get("path", "")))
            if (p == prefix or p.startswith(prefix + "/")) and p not in whisparr_stash_paths:
                out["stash_not_in_whisparr"].append({"id": str(sc.get("id")), "title": "", "path": p})
    return out


def counts(report: dict[str, list[dict[str, str]]]) -> dict[str, int]:
    return {k: len(v) for k, v in report.items()}


def to_csv(rows: list[dict[str, str]]) -> str:
    buf = io.StringIO()
    fields = ["id", "title", "path", "whisparr_stash_id", "stash_id"]
    w = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: _csv_safe(r.get(k, "")) for k in fields})
    return buf.getvalue()


def _csv_safe(v: str) -> str:
    # Neutralise spreadsheet formula injection.
    return "'" + v if v[:1] in {"=", "+", "-", "@"} else v


async def run_qa(ctx: Context) -> dict[str, list[dict[str, str]]]:
    s = ctx.settings
    movies = await ctx.whisparr.movies()
    scenes = await ctx.stash.all_scenes()
    report = build_qa(movies, scenes, s.path_map_whisparr, s.path_map_stash)
    ctx.db.kv_set("qa_counts", counts(report))
    return report
