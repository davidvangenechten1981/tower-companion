"""Prowlarr client (read-only status). API v1."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from companion.clients.base import UpstreamError, request_with_retry
from companion.db import parse_iso


class ProwlarrClient:
    def __init__(self, base_url: str, api_key: str, backoff: float = 1.0) -> None:
        self.base = base_url.rstrip("/") + "/api/v1"
        self._headers = {"X-Api-Key": api_key}
        self._backoff = backoff

    async def _get(self, path: str) -> Any:
        resp = await request_with_retry(
            "GET", f"{self.base}{path}", headers=self._headers, backoff=self._backoff
        )
        if resp.status_code >= 400:
            raise UpstreamError(f"HTTP {resp.status_code} op Prowlarr", resp.status_code)
        return resp.json()

    async def version(self) -> str:
        return str((await self._get("/system/status")).get("version", ""))

    async def health_issues(self) -> int:
        items: list[dict[str, Any]] = await self._get("/health") or []
        return len([h for h in items if str(h.get("type", "")).lower() in {"warning", "error"}])

    async def disabled_indexers(self) -> int:
        """Indexers that are temporarily disabled because of failures."""
        items: list[dict[str, Any]] = await self._get("/indexerstatus") or []
        now = datetime.now(UTC)
        count = 0
        for it in items:
            till = parse_iso(it.get("disabledTill"))
            if till is not None and till > now:
                count += 1
        return count
