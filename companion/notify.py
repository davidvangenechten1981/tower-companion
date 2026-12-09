"""Notification channels, quiet hours, bundling and a retry outbox.

Messages must never contain titles unless explicitly enabled by the caller.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from companion.clients.base import SSL_CONTEXT, TIMEOUT
from companion.config import Settings
from companion.db import Database, utcnow

log = logging.getLogger(__name__)
LEVELS = {"info": 0, "warning": 1, "critical": 2}
NTFY_PRIORITY = {"info": "3", "warning": "4", "critical": "5"}
MAX_ATTEMPTS = 6


@dataclass
class Channel:
    index: int
    type: str
    url: str
    token: str
    pushover_user: str
    pushover_token: str
    min_level: str

    @property
    def active(self) -> bool:
        return self.type != "none"


def _parse_hhmm(value: str) -> time | None:
    try:
        hh, mm = value.split(":")
        return time(int(hh), int(mm))
    except ValueError:
        return None


class Notifier:
    def __init__(self, settings: Settings, db: Database | None = None) -> None:
        self.s = settings
        self.db = db

    # ---- configuration ----
    def channels(self) -> list[Channel]:
        s = self.s
        return [
            Channel(
                0,
                s.notify_type,
                s.notify_url,
                s.notify_token,
                s.pushover_user,
                s.pushover_token,
                s.notify_min_level,
            ),
            Channel(
                1,
                s.notify2_type,
                s.notify2_url,
                s.notify2_token,
                s.notify2_pushover_user,
                s.notify2_pushover_token,
                s.notify2_min_level,
            ),
        ]

    def enabled(self) -> bool:
        return any(c.active for c in self.channels())

    def passes_level(self, level: str) -> bool:
        return LEVELS.get(level, 0) >= LEVELS.get(self.s.notify_min_level, 1)

    def quiet_until(self, now: datetime | None = None) -> datetime | None:
        """End of the current quiet period (UTC), or None when not in quiet hours."""
        start, end = _parse_hhmm(self.s.notify_quiet_start), _parse_hhmm(self.s.notify_quiet_end)
        if start is None or end is None or start == end:
            return None
        tz = ZoneInfo(self.s.tz)
        local = (now or utcnow()).astimezone(tz)
        t = local.time()
        inside = (start <= t < end) if start < end else (t >= start or t < end)
        if not inside:
            return None
        end_dt = datetime.combine(local.date(), end, tzinfo=tz)
        if end_dt <= local:
            end_dt += timedelta(days=1)
        return end_dt.astimezone(utcnow().tzinfo)

    # ---- sending ----
    async def send(
        self, title: str, message: str, level: str = "info", event: str = "", force: bool = False
    ) -> bool:
        """Deliver, or queue for later. Returns True when delivered or queued. Never raises."""
        accepted = False
        now = utcnow()
        for ch in self.channels():
            if not ch.active or not (force or LEVELS.get(level, 0) >= LEVELS.get(ch.min_level, 1)):
                continue
            hold: datetime | None = None
            bundle = False
            if not force and level != "critical" and self.db is not None:
                hold = self.quiet_until(now)
                if self.s.notify_bundle_minutes > 0:
                    bundle = True
                    later = now + timedelta(minutes=self.s.notify_bundle_minutes)
                    hold = max(hold, later) if hold else later
            if hold and self.db is not None:
                self.db.outbox_add(ch.index, title, message, level, event, hold, 0, bundle)
                accepted = True
                continue
            if await self._deliver(ch, title, message, level, event):
                accepted = True
            elif self.db is not None:
                self.db.outbox_add(
                    ch.index, title, message, level, event, now + timedelta(minutes=1), 1, False
                )
                accepted = True
        return accepted

    async def send_test(self) -> bool:
        """Test message to all active channels, ignoring levels and queues."""
        results = [
            await self._deliver(ch, "Companion", "Testmelding van Companion.", "info", "test")
            for ch in self.channels()
            if ch.active
        ]
        return bool(results) and all(results)

    async def flush(self) -> tuple[int, int]:
        """Send queued messages that are due. Returns (delivered, failed)."""
        if self.db is None:
            return 0, 0
        now = utcnow()
        due = self.db.outbox_due(now)
        channels = {c.index: c for c in self.channels()}
        delivered = failed = 0
        by_channel: dict[int, list[dict[str, Any]]] = {}
        for row in due:
            by_channel.setdefault(int(row["channel"]), []).append(row)
        for idx, rows in by_channel.items():
            ch = channels.get(idx)
            if ch is None or not ch.active:
                self.db.outbox_delete([int(r["id"]) for r in rows])
                continue
            batches: list[list[dict[str, Any]]] = []
            bundled = [r for r in rows if r["bundleable"]]
            if len(bundled) > 1:
                batches.append(bundled)
                batches.extend([r] for r in rows if not r["bundleable"])
            else:
                batches.extend([r] for r in rows)
            for batch in batches:
                if len(batch) > 1:
                    level = max((str(r["level"]) for r in batch), key=lambda lv: LEVELS.get(lv, 0))
                    title = f"Companion – {len(batch)} meldingen"
                    message = "\n".join(f"• {r['message']}" for r in batch)
                    event = "bundle"
                else:
                    r = batch[0]
                    title, message, level, event = (
                        str(r["title"]),
                        str(r["message"]),
                        str(r["level"]),
                        str(r["event"]),
                    )
                if await self._deliver(ch, title, message, level, event):
                    delivered += len(batch)
                    self.db.outbox_delete([int(r["id"]) for r in batch])
                else:
                    failed += len(batch)
                    for r in batch:
                        attempts = int(r["attempts"]) + 1
                        if attempts >= MAX_ATTEMPTS:
                            self.db.outbox_delete([int(r["id"])])
                            log.warning("melding definitief opgegeven na %s pogingen", attempts)
                        else:
                            wait = timedelta(minutes=min(60, 2**attempts))
                            self.db.outbox_retry(int(r["id"]), attempts, now + wait)
        return delivered, failed

    async def _deliver(self, ch: Channel, title: str, message: str, level: str, event: str) -> bool:
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, verify=SSL_CONTEXT) as client:
                if ch.type == "ntfy":
                    headers = {
                        "Title": title,
                        "Priority": NTFY_PRIORITY.get(level, "3"),
                        "Tags": level,
                    }
                    if ch.token:
                        headers["Authorization"] = f"Bearer {ch.token}"
                    resp = await client.post(ch.url, content=message.encode(), headers=headers)
                elif ch.type == "pushover":
                    resp = await client.post(
                        "https://api.pushover.net/1/messages.json",
                        data={
                            "token": ch.pushover_token,
                            "user": ch.pushover_user,
                            "title": title,
                            "message": message,
                            "priority": {"info": 0, "warning": 0, "critical": 1}.get(level, 0),
                        },
                    )
                elif ch.type == "discord":
                    resp = await client.post(ch.url, json={"content": f"**{title}**\n{message}"})
                elif ch.type == "webhook":
                    resp = await client.post(
                        ch.url, json={"title": title, "message": message, "level": level, "event": event}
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
