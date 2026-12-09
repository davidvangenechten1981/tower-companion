"""Path mapping and Whisparr <-> Stash linking."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any


def norm(path: str) -> str:
    return unicodedata.normalize("NFC", path.replace("\\", "/")).rstrip("/")


def map_path(path: str, src_prefix: str, dst_prefix: str) -> str:
    p, s, d = norm(path), norm(src_prefix), norm(dst_prefix)
    if p == s or p.startswith(s + "/"):
        return d + p[len(s) :]
    return p


def movie_file_path(movie: dict[str, Any]) -> str | None:
    mf = movie.get("movieFile") or {}
    if mf.get("path"):
        return str(mf["path"])
    if mf.get("relativePath") and movie.get("path"):
        return f"{str(movie['path']).rstrip('/')}/{mf['relativePath']}"
    return None


def stashdb_id(scene: dict[str, Any]) -> str | None:
    for sid in scene.get("stash_ids") or []:
        if "stashdb.org" in str(sid.get("endpoint", "")):
            return str(sid.get("stash_id"))
    return None


@dataclass
class Link:
    movie: dict[str, Any]
    scene: dict[str, Any] | None
    stash_path: str | None


class Linker:
    """Index Stash scenes and link Whisparr movies on file path, then on StashDB id."""

    def __init__(self, scenes: list[dict[str, Any]], map_whisparr: str, map_stash: str) -> None:
        self.map_whisparr = map_whisparr
        self.map_stash = map_stash
        self.by_path: dict[str, dict[str, Any]] = {}
        self.by_stash_id: dict[str, dict[str, Any]] = {}
        for sc in scenes:
            for f in sc.get("files") or []:
                if f.get("path"):
                    self.by_path[norm(str(f["path"]))] = sc
            sid = stashdb_id(sc)
            if sid:
                self.by_stash_id[sid] = sc

    def stash_path_for(self, movie: dict[str, Any]) -> str | None:
        raw = movie_file_path(movie)
        return map_path(raw, self.map_whisparr, self.map_stash) if raw else None

    def link(self, movie: dict[str, Any]) -> Link:
        sp = self.stash_path_for(movie)
        scene = self.by_path.get(sp) if sp else None
        if scene is None and movie.get("stashId"):
            scene = self.by_stash_id.get(str(movie["stashId"]))
        return Link(movie, scene, sp)
