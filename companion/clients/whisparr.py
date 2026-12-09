"""Whisparr v3 REST client (Radarr-based; a scene is a `movie` record)."""

from __future__ import annotations

from typing import Any

from companion.clients.base import UpstreamError, request_with_retry


def is_scene(movie: dict[str, Any]) -> bool:
    item_type = movie.get("itemType")
    # Tolerant: if the field is missing, treat the record as a scene.
    return item_type is None or str(item_type).lower() == "scene"


class WhisparrClient:
    def __init__(self, base_url: str, api_key: str, backoff: float = 1.0) -> None:
        self.base = base_url.rstrip("/") + "/api/v3"
        self._headers = {"X-Api-Key": api_key}
        self._backoff = backoff

    async def _req(self, method: str, path: str, **kw: Any) -> Any:
        resp = await request_with_retry(
            method, f"{self.base}{path}", headers=self._headers, backoff=self._backoff, **kw
        )
        if resp.status_code >= 400:
            raise UpstreamError(f"HTTP {resp.status_code} op {method} {path.split('?')[0]}", resp.status_code)
        if not resp.content:
            return None
        return resp.json()

    async def system_status(self) -> dict[str, Any]:
        return dict(await self._req("GET", "/system/status"))

    async def health(self) -> list[dict[str, Any]]:
        return list(await self._req("GET", "/health") or [])

    async def queue_status(self) -> dict[str, Any]:
        return dict(await self._req("GET", "/queue/status") or {})

    async def queue(self) -> list[dict[str, Any]]:
        data = await self._req("GET", "/queue", params={"page": 1, "pageSize": 200, "includeMovie": "false"})
        return list((data or {}).get("records", []))

    async def wanted_missing_total(self) -> int:
        data = await self._req("GET", "/wanted/missing", params={"page": 1, "pageSize": 1})
        return int((data or {}).get("totalRecords", 0))

    async def wanted_cutoff_total(self) -> int:
        data = await self._req("GET", "/wanted/cutoff", params={"page": 1, "pageSize": 1})
        return int((data or {}).get("totalRecords", 0))

    async def diskspace(self) -> list[dict[str, Any]]:
        return list(await self._req("GET", "/diskspace") or [])

    async def statistics(self) -> dict[str, Any] | None:
        try:
            data = await self._req("GET", "/statistics")
        except UpstreamError as exc:
            if exc.status == 404:
                return None
            raise
        return dict(data) if isinstance(data, dict) else None

    async def movies(self) -> list[dict[str, Any]]:
        return list(await self._req("GET", "/movie") or [])

    async def movie(self, movie_id: int) -> dict[str, Any]:
        return dict(await self._req("GET", f"/movie/{movie_id}"))

    async def tags(self) -> list[dict[str, Any]]:
        return list(await self._req("GET", "/tag") or [])

    async def unmonitor(self, movie_ids: list[int]) -> int:
        """WRITE call. Only call behind dry-run / confirmation."""
        resp = await request_with_retry(
            "PUT",
            f"{self.base}/movie/editor",
            headers=self._headers,
            json={"movieIds": movie_ids, "monitored": False},
            backoff=self._backoff,
        )
        return resp.status_code

    async def delete(self, movie_id: int, add_import_exclusion: bool) -> int:
        """WRITE call. Only call behind dry-run / confirmation."""
        resp = await request_with_retry(
            "DELETE",
            f"{self.base}/movie/{movie_id}",
            headers=self._headers,
            params={
                "deleteFiles": "true",
                "addImportExclusion": "true" if add_import_exclusion else "false",
            },
            backoff=self._backoff,
        )
        return resp.status_code

    async def monitor(self, movie_ids: list[int]) -> int:
        """WRITE call (undo of unmonitor)."""
        resp = await request_with_retry(
            "PUT",
            f"{self.base}/movie/editor",
            headers=self._headers,
            json={"movieIds": movie_ids, "monitored": True},
            backoff=self._backoff,
        )
        return resp.status_code

    async def ensure_tag(self, label: str) -> int:
        """WRITE call when the tag does not exist yet. Returns the tag id."""
        for tag in await self.tags():
            if str(tag.get("label", "")).lower() == label.lower():
                return int(tag["id"])
        created = await self._req("POST", "/tag", json={"label": label})
        return int((created or {})["id"])

    async def find_tag(self, label: str) -> int | None:
        for tag in await self.tags():
            if str(tag.get("label", "")).lower() == label.lower():
                return int(tag["id"])
        return None

    async def apply_tag(self, movie_ids: list[int], tag_id: int, add: bool = True) -> int:
        """WRITE call: add or remove one tag on many items."""
        resp = await request_with_retry(
            "PUT",
            f"{self.base}/movie/editor",
            headers=self._headers,
            json={"movieIds": movie_ids, "tags": [tag_id], "applyTags": "add" if add else "remove"},
            backoff=self._backoff,
        )
        return resp.status_code
