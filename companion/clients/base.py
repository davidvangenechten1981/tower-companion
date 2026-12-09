"""Shared HTTP helper: timeouts, retries with backoff."""

from __future__ import annotations

import asyncio
import ssl
from typing import Any

import httpx

TIMEOUT = 10.0
# Loading CA certificates is slow; do it once and share the context.
SSL_CONTEXT = ssl.create_default_context()
RETRIES = 3


class UpstreamError(Exception):
    """Upstream service failed. Message contains no sensitive data."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


async def request_with_retry(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json: Any = None,
    backoff: float = 1.0,
    retries: int = RETRIES,
) -> httpx.Response:
    """Retry on network errors and 5xx; 4xx is returned to the caller as-is."""
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, verify=SSL_CONTEXT) as client:
                resp = await client.request(method, url, headers=headers, params=params, json=json)
            if resp.status_code < 500:
                return resp
            last = UpstreamError(f"HTTP {resp.status_code}", resp.status_code)
        except httpx.HTTPError as exc:
            last = UpstreamError(f"netwerkfout ({type(exc).__name__})")
        if attempt < retries:
            await asyncio.sleep(backoff * (2**attempt))
    assert last is not None
    raise last
