"""Named jobs that can run on a schedule or on demand ("Nu uitvoeren")."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from companion.context import Context
from companion.jobs import collector, digest, maintenance, qa, watchdog


async def _flush_outbox(ctx: Context) -> None:
    await ctx.notifier.flush()


JobFn = Callable[[Context], Awaitable[object]]

JOBS: dict[str, tuple[str, JobFn]] = {
    "collector": ("Meting uitvoeren", collector.collect),
    "watchdog": ("Waakhond uitvoeren", watchdog.run_watchdog),
    "digest": ("Digest nu versturen", digest.send_digest),
    "weekly_digest": ("Weekoverzicht nu versturen", digest.send_weekly_digest),
    "qa": ("QA-rapport maken", qa.run_qa),
    "backup": ("Back-up maken", maintenance.run_backup),
    "outbox": ("Meldingswachtrij legen", _flush_outbox),
}
