"""Stash GraphQL client."""

from __future__ import annotations

import re
from typing import Any

from companion.clients.base import UpstreamError, request_with_retry

SCENES_QUERY = """
query($page:Int!,$per:Int!){
  findScenes(filter:{page:$page, per_page:$per}){
    count
    scenes{ id rating100 play_count o_counter created_at last_played_at
            files{ path } stash_ids{ endpoint stash_id } }
  }
}
"""
SCENES_QUERY_EXT = """
query($page:Int!,$per:Int!){
  findScenes(filter:{page:$page, per_page:$per}){
    count
    scenes{ id rating100 play_count o_counter created_at last_played_at
            studio{ name } performers{ name }
            files{ path width height video_codec size } stash_ids{ endpoint stash_id } }
  }
}
"""
_FIELD_RE = re.compile(r'Cannot query field "(\w+)"')


class StashFieldError(UpstreamError):
    pass


class StashClient:
    def __init__(self, base_url: str, api_key: str, backoff: float = 1.0) -> None:
        self.url = base_url.rstrip("/") + "/graphql"
        self._headers = {"ApiKey": api_key}
        self._backoff = backoff

    async def _gql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        resp = await request_with_retry(
            "POST",
            self.url,
            headers=self._headers,
            json={"query": query, "variables": variables or {}},
            backoff=self._backoff,
        )
        if resp.status_code >= 400:
            raise UpstreamError(f"HTTP {resp.status_code} op Stash", resp.status_code)
        body = resp.json()
        errors = body.get("errors")
        if errors:
            msg = str(errors[0].get("message", ""))
            m = _FIELD_RE.search(msg)
            if m:
                raise StashFieldError(f"veld {m.group(1)} niet gevonden – Stash-versie?")
            raise UpstreamError("GraphQL-fout van Stash")
        return dict(body.get("data") or {})

    async def version(self) -> str:
        data = await self._gql("{ version { version } }")
        return str((data.get("version") or {}).get("version", ""))

    async def jobs(self) -> list[dict[str, Any]]:
        data = await self._gql("{ jobQueue { id status description progress } }")
        return list(data.get("jobQueue") or [])

    async def scene_count(self) -> int:
        data = await self._gql("{ findScenes(filter:{per_page:1}){ count } }")
        return int((data.get("findScenes") or {}).get("count", 0))

    async def all_scenes(self, per_page: int = 500, extended: bool = False) -> list[dict[str, Any]]:
        scenes: list[dict[str, Any]] = []
        page = 1
        while True:
            data = await self._gql(
                SCENES_QUERY_EXT if extended else SCENES_QUERY, {"page": page, "per": per_page}
            )
            block = data.get("findScenes") or {}
            batch = list(block.get("scenes") or [])
            scenes.extend(batch)
            if not batch or len(scenes) >= int(block.get("count", 0)):
                return scenes
            page += 1

    async def scene_exists_by_path(self, path: str) -> bool:
        query = (
            "query($p:String!){ findScenes(scene_filter:{path:{value:$p, modifier:EQUALS}},"
            "filter:{per_page:1}){ count } }"
        )
        data = await self._gql(query, {"p": path})
        return int((data.get("findScenes") or {}).get("count", 0)) > 0

    async def probe_fields(self) -> dict[str, bool]:
        """Check which expected scene fields exist (names only)."""
        out: dict[str, bool] = {}
        for field in ("rating100", "play_count", "o_counter", "last_played_at", "created_at"):
            try:
                await self._gql(f"{{ findScenes(filter:{{per_page:1}}){{ scenes{{ {field} }} }} }}")
                out[field] = True
            except StashFieldError:
                out[field] = False
        return out
