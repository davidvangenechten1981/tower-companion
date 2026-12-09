"""Reachability check for the Whisparr metadata API."""

from __future__ import annotations

import httpx

from companion.clients.base import SSL_CONTEXT, TIMEOUT


async def metadata_reachable(url: str) -> bool:
    """Any HTTP answer below 500 within the timeout counts as reachable."""
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, verify=SSL_CONTEXT, follow_redirects=True) as client:
            resp = await client.get(url)
        return resp.status_code < 500
    except httpx.HTTPError:
        return False
