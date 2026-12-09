"""Notification channels. Messages must never contain titles unless explicitly enabled."""

from __future__ import annotations

import logging

import httpx

from companion.clients.base import SSL_CONTEXT, TIMEOUT
from companion.config import Settings

log = logging.getLogger(__name__)
LEVELS = {"info": 0, "warning": 1, "critical": 2}
NTFY_PRIORITY = {"info": "3", "warning": "4", "critical": "5"}


class Notifier:
    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def enabled(self) -> bool:
        return self.s.notify_type != "none"

    def passes_level(self, level: str) -> bool:
        return LEVELS.get(level, 0) >= LEVELS.get(self.s.notify_min_level, 1)

    async def send(
        self, title: str, message: str, level: str = "info", event: str = "", force: bool = False
    ) -> bool:
        """Send a notification. Returns True when delivered. Never raises."""
        if not self.enabled() or not (force or self.passes_level(level)):
            return False
        return await self._deliver(title, message, level, event)

    async def send_test(self) -> bool:
        """Test message, ignores the minimum level."""
        if not self.enabled():
            return False
        return await self._deliver("Companion", "Testmelding van Companion.", "info", "test")

    async def _deliver(self, title: str, message: str, level: str, event: str) -> bool:
        s = self.s
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, verify=SSL_CONTEXT) as client:
                if s.notify_type == "ntfy":
                    headers = {
                        "Title": title,
                        "Priority": NTFY_PRIORITY.get(level, "3"),
                        "Tags": level,
                    }
                    if s.notify_token:
                        headers["Authorization"] = f"Bearer {s.notify_token}"
                    resp = await client.post(s.notify_url, content=message.encode(), headers=headers)
                elif s.notify_type == "pushover":
                    resp = await client.post(
                        "https://api.pushover.net/1/messages.json",
                        data={
                            "token": s.pushover_token,
                            "user": s.pushover_user,
                            "title": title,
                            "message": message,
                            "priority": {"info": 0, "warning": 0, "critical": 1}.get(level, 0),
                        },
                    )
                elif s.notify_type == "discord":
                    resp = await client.post(s.notify_url, json={"content": f"**{title}**\n{message}"})
                elif s.notify_type == "webhook":
                    resp = await client.post(
                        s.notify_url,
                        json={"title": title, "message": message, "level": level, "event": event},
                    )
                else:
                    return False
            if resp.status_code >= 400:
                log.warning("melding mislukt: HTTP %s", resp.status_code)
                return False
            return True
        except httpx.HTTPError as exc:
            log.warning("melding mislukt: %s", type(exc).__name__)
            return False
