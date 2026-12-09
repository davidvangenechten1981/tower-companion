"""SABnzbd client (read-only status)."""

from __future__ import annotations

from typing import Any

from companion.clients.base import UpstreamError, request_with_retry


class SabClient:
    def __init__(self, base_url: str, api_key: str, backoff: float = 1.0) -> None:
        self.url = base_url.rstrip("/") + "/api"
        self._key = api_key
        self._backoff = backoff

    async def _call(self, mode: str) -> dict[str, Any]:
        resp = await request_with_retry(
            "GET",
            self.url,
            params={"mode": mode, "output": "json", "apikey": self._key},
            backoff=self._backoff,
        )
        if resp.status_code >= 400:
            raise UpstreamError(f"HTTP {resp.status_code} op SABnzbd", resp.status_code)
        body = resp.json()
        if isinstance(body, dict) and body.get("error"):
            raise UpstreamError("SABnzbd weigerde het verzoek (API-sleutel?)")
        return dict(body)

    async def version(self) -> str:
        return str((await self._call("version")).get("version", ""))

    async def queue(self) -> dict[str, Any]:
        q = (await self._call("queue")).get("queue") or {}
        return {
            "status": str(q.get("status", "")),
            "slots": int(q.get("noofslots", 0) or 0),
            "paused": bool(q.get("paused", False)),
        }
