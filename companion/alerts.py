"""Alert lifecycle: raise with cooldown de-duplication, resolve with notification."""

from __future__ import annotations

from datetime import timedelta

from companion.config import Settings
from companion.db import Database, parse_iso, utcnow
from companion.notify import Notifier


class AlertManager:
    def __init__(self, db: Database, notifier: Notifier, settings: Settings) -> None:
        self.db = db
        self.notifier = notifier
        self.s = settings

    async def raise_alert(self, key: str, type_: str, level: str, subject_id: str, message: str) -> bool:
        """Create/refresh an alert; notify at most once per cooldown. Returns True if notified."""
        existing = self.db.open_alert(key)
        if existing is None:
            alert_id = self.db.create_alert(key, type_, level, subject_id, message)
            sent = await self.notifier.send("Companion – waarschuwing", message, level, type_)
            if sent:
                self.db.touch_alert(alert_id, message, notified=True)
            return sent
        last = parse_iso(existing["last_notified"])
        cooldown = timedelta(minutes=self.s.alert_cooldown_minutes)
        if existing["ignored"] or (last is not None and utcnow() - last < cooldown):
            self.db.touch_alert(existing["id"], message)
            return False
        sent = await self.notifier.send("Companion – waarschuwing", message, level, type_)
        self.db.touch_alert(existing["id"], message, notified=sent)
        return sent

    async def resolve(self, key: str, message: str) -> bool:
        existing = self.db.open_alert(key)
        if existing is None:
            return False
        self.db.resolve_alert(existing["id"])
        if existing["ignored"]:
            return False
        return await self.notifier.send("Companion – opgelost", message, "info", existing["type"])

    async def reconcile(self, active: dict[str, tuple[str, str, str, str]], managed_types: set[str]) -> None:
        """active: key -> (type, level, subject_id, message). Resolve open alerts of the
        managed types that are no longer active."""
        for key, (type_, level, subject, message) in active.items():
            await self.raise_alert(key, type_, level, subject, message)
        for alert in self.db.open_alerts():
            if alert["type"] in managed_types and alert["key"] not in active:
                await self.resolve(alert["key"], f"Opgelost: {_label(alert['type'])}")


def _label(type_: str) -> str:
    return {
        "stuck_grab": "vastgelopen grab",
        "queue_problem": "wachtrij-probleem",
        "not_in_stash": "import niet in Stash",
        "health": "health-probleem",
        "disk": "schijfruimte",
        "metadata": "metadata-API onbereikbaar",
        "whisparr_down": "Whisparr onbereikbaar",
        "stash_down": "Stash onbereikbaar",
        "webhook_silent": "webhook zwijgt",
        "disk_forecast": "schijf loopt vol",
        "sab_down": "SABnzbd onbereikbaar",
        "prowlarr_down": "Prowlarr onbereikbaar",
        "indexers": "indexers uitgeschakeld",
    }.get(type_, type_)
