"""FastAPI application factory, lifespan and scheduler."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from companion.auth import LoginLimiter, LoginRequired
from companion.config import Settings, get_settings
from companion.context import Context
from companion.jobs import maintenance, retention
from companion.jobs.registry import JOBS
from companion.logging import setup_logging
from companion.routes import api, ui, webhook

log = logging.getLogger(__name__)
BASE = Path(__file__).parent


def _safe(
    name: str, fn: Callable[[Context], Awaitable[object]], ctx: Context
) -> Callable[[], Awaitable[None]]:
    async def runner() -> None:
        try:
            await fn(ctx)
        except Exception as exc:  # a job must never crash the scheduler
            log.error("job %s mislukt: %s", name, type(exc).__name__)

    return runner


async def _retention_report_job(ctx: Context) -> None:
    rules, _ = retention.load_rules(ctx.settings.rules_file)
    if rules is None:
        return
    report = await retention.build_report(ctx, rules)  # dry-run only; never executes
    ctx.db.kv_set(
        "retention_counts",
        {name: len(items) for name, items in report.by_rule().items()},
    )


def build_scheduler(ctx: Context) -> AsyncIOScheduler:
    s = ctx.settings
    tz = ZoneInfo(s.tz)
    sched = AsyncIOScheduler(timezone=tz)

    def add(name: str, trigger: object, fn: Callable[[Context], Awaitable[object]] | None = None) -> None:
        sched.add_job(_safe(name, fn or JOBS[name][1], ctx), trigger, id=name)

    add("collector", IntervalTrigger(minutes=s.collect_interval_minutes, timezone=tz))
    add("watchdog", IntervalTrigger(minutes=15, timezone=tz))
    add("outbox", IntervalTrigger(minutes=1, timezone=tz))
    if s.digest_enabled:
        hh, mm = (int(x) for x in s.digest_time.split(":"))
        add("digest", CronTrigger(hour=hh, minute=mm, timezone=tz))
        if s.digest_weekly_enabled:
            add(
                "weekly_digest", CronTrigger(day_of_week=s.digest_weekly_day, hour=hh, minute=mm, timezone=tz)
            )
    add("qa", CronTrigger(day_of_week="sun", hour=4, timezone=tz))
    add("maintenance", CronTrigger(hour=3, minute=30, timezone=tz), maintenance.run_maintenance)
    rules, _ = retention.load_rules(s.rules_file)
    cron = rules.schedule if rules else "0 3 * * 0"
    add("retention", CronTrigger.from_crontab(cron, timezone=tz), _retention_report_job)
    return sched


def create_app(
    settings: Settings | None = None, ctx: Context | None = None, run_scheduler: bool = True
) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings.log_level, settings.secrets())
    context = ctx or Context.build(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        sched = None
        if run_scheduler:
            sched = build_scheduler(context)
            sched.start()
            log.info("scheduler gestart")
        yield
        if sched:
            sched.shutdown(wait=False)

    app = FastAPI(title="Companion", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.ctx = context
    app.state.limiter = LoginLimiter()
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret or "ongeconfigureerd",
        max_age=settings.session_hours * 3600,
        same_site="lax",
        https_only=settings.cookie_secure,
        session_cookie="companion_session",
    )
    app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")

    @app.exception_handler(LoginRequired)
    async def _login_required(request: Request, exc: LoginRequired) -> Response:
        return RedirectResponse("/login", status_code=303)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(webhook.router)
    app.include_router(api.router)
    app.include_router(ui.router)
    return app
