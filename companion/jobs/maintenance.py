"""Backups and cleanup."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from companion.context import Context
from companion.db import utcnow

log = logging.getLogger(__name__)
BACKUP_RE = re.compile(r"^companion-\d{8}-\d{6}\.db$")


def backup_dir(ctx: Context) -> Path:
    return Path(ctx.settings.data_dir) / "backups"


def list_backups(ctx: Context) -> list[Path]:
    d = backup_dir(ctx)
    return sorted((p for p in d.glob("companion-*.db") if BACKUP_RE.match(p.name)), reverse=True)


async def run_backup(ctx: Context) -> str:
    d = backup_dir(ctx)
    d.mkdir(parents=True, exist_ok=True)
    name = f"companion-{utcnow().strftime('%Y%m%d-%H%M%S')}.db"
    ctx.db.backup_to(str(d / name))
    for old in list_backups(ctx)[max(ctx.settings.backup_keep, 1) :]:
        old.unlink(missing_ok=True)
    log.info("back-up gemaakt")
    return name


async def run_maintenance(ctx: Context) -> None:
    await run_backup(ctx)
    counts = ctx.db.purge_old(ctx.settings.event_retention_days)
    log.info("opruiming: %s", counts)
