"""Web UI (Jinja2 + HTMX). Everything except /login requires a session."""

from __future__ import annotations

import hmac
import logging
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from companion.auth import csrf_token, csrf_valid, require_login, verify_password
from companion.clients.metadata import metadata_reachable
from companion.context import Context
from companion.db import utcnow
from companion.jobs import qa as qa_job
from companion.jobs import retention as retention_job

log = logging.getLogger(__name__)
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))
router = APIRouter()
auth = [Depends(require_login)]


def _ctx(request: Request) -> Context:
    return request.app.state.ctx  # type: ignore[no-any-return]


def render(request: Request, name: str, **data: Any) -> HTMLResponse:
    data["csrf"] = csrf_token(request)
    data["user"] = request.session.get("user")
    return templates.TemplateResponse(request, name, data)


def forbidden() -> Response:
    return HTMLResponse("Ongeldig of verlopen formulier. Vernieuw de pagina en probeer opnieuw.", 400)


# ---------- login ----------
@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return render(request, "login.html", error=None)


@router.post("/login", response_model=None)
async def login(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    csrf_token_field: str = Form("", alias="csrf_token"),
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    limiter = request.app.state.limiter
    client = request.client.host if request.client else "onbekend"
    if limiter.blocked(client):
        return render(request, "login.html", error="Te veel pogingen. Probeer het over 5 minuten opnieuw.")
    user_ok = hmac.compare_digest(username.encode(), ctx.settings.ui_username.encode())
    pass_ok = verify_password(password, ctx.settings.ui_password_hash)
    if user_ok and pass_ok:
        limiter.success(client)
        csrf = request.session.get("csrf")
        request.session.clear()
        request.session["csrf"] = csrf
        request.session["user"] = ctx.settings.ui_username
        return RedirectResponse("/", status_code=303)
    limiter.fail(client)
    log.warning("mislukte login")
    return render(request, "login.html", error="Onjuiste gebruikersnaam of wachtwoord.")


@router.post("/logout", response_model=None)
async def logout(request: Request, csrf_token_field: str = Form("", alias="csrf_token")) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---------- dashboard ----------
def _chart(values: list[float | None], width: int = 300, height: int = 60) -> str:
    pts = [v for v in values if v is not None]
    if len(pts) < 2:
        return ""
    lo, hi = min(pts), max(pts)
    span = (hi - lo) or 1.0
    step = width / (len(pts) - 1)
    return " ".join(
        f"{i * step:.1f},{height - 4 - (v - lo) / span * (height - 8):.1f}" for i, v in enumerate(pts)
    )


def _tiles_data(ctx: Context) -> dict[str, Any]:
    snap = ctx.db.latest_snapshot() or {}
    history = ctx.db.snapshots_since(utcnow() - timedelta(days=7))
    return {
        "snap": snap,
        "w": snap.get("whisparr", {}),
        "st": snap.get("stash", {}),
        "meta": snap.get("metadata", {}),
        "queue_chart": _chart([h.get("whisparr", {}).get("queue_total") for h in history]),
        "disk_chart": _chart([h.get("whisparr", {}).get("free_gb") for h in history]),
        "open_alerts": len(ctx.db.open_alerts()),
    }


@router.get("/", response_class=HTMLResponse, dependencies=auth)
async def dashboard(request: Request) -> HTMLResponse:
    return render(request, "dashboard.html", **_tiles_data(_ctx(request)))


@router.get("/ui/tiles", response_class=HTMLResponse, dependencies=auth)
async def tiles(request: Request) -> HTMLResponse:
    return render(request, "_tiles.html", **_tiles_data(_ctx(request)))


# ---------- alerts ----------
@router.get("/alerts", response_class=HTMLResponse, dependencies=auth)
async def alerts_page(request: Request) -> HTMLResponse:
    db = _ctx(request).db
    return render(request, "alerts.html", open=db.open_alerts(), resolved=db.resolved_alerts())


@router.post("/alerts/{alert_id}/ignore", response_model=None, dependencies=auth)
async def alert_ignore(
    request: Request, alert_id: int, csrf_token_field: str = Form("", alias="csrf_token")
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    _ctx(request).db.ignore_alert(alert_id)
    return RedirectResponse("/alerts", status_code=303)


# ---------- events ----------
@router.get("/events", response_class=HTMLResponse, dependencies=auth)
async def events_page(request: Request, type: str = "") -> HTMLResponse:
    db = _ctx(request).db
    return render(
        request,
        "events.html",
        events=db.list_events(type or None, 500),
        types=sorted(db.event_types()),
        selected=type,
    )


# ---------- retention ----------
@router.get("/retention", response_class=HTMLResponse, dependencies=auth)
async def retention_page(request: Request, run: int = 0) -> HTMLResponse:
    ctx = _ctx(request)
    rules, error = retention_job.load_rules(ctx.settings.rules_file)
    report = None
    fetch_error = None
    if rules and run:
        try:
            report = await retention_job.build_report(ctx, rules)
        except Exception as exc:
            fetch_error = f"Rapport maken mislukt ({type(exc).__name__})"
    return render(
        request,
        "retention.html",
        rules=rules,
        error=error,
        report=report,
        fetch_error=fetch_error,
        history=ctx.db.list_actions(100),
        by_rule=report.by_rule() if report else {},
        max_actions=ctx.settings.retention_max_actions_per_run,
    )


@router.post("/retention/execute", response_class=HTMLResponse, dependencies=auth)
async def retention_execute(
    request: Request,
    rule: str = Form(""),
    confirm: str = Form(""),
    ids: list[int] = Form(default_factory=list),  # noqa: B008
    csrf_token_field: str = Form("", alias="csrf_token"),
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    rules, error = retention_job.load_rules(ctx.settings.rules_file)
    if rules is None:
        return render(request, "message.html", message=error or "Bewaarregels uitgeschakeld")
    if not ids:
        return render(request, "message.html", message="Geen items geselecteerd.")
    res = await retention_job.execute_rule(ctx, rules, rule, ids, confirmed=confirm == "yes")
    msg = res.refused or f"Uitgevoerd: {res.done} gelukt, {res.failed} mislukt."
    return render(request, "message.html", message=msg)


# ---------- QA ----------
@router.get("/qa", response_class=HTMLResponse, dependencies=auth)
async def qa_page(request: Request, run: int = 0) -> HTMLResponse:
    ctx = _ctx(request)
    error = None
    if run:
        try:
            request.app.state.qa = await qa_job.run_qa(ctx)
        except Exception as exc:
            error = f"QA-rapport maken mislukt ({type(exc).__name__})"
    report = getattr(request.app.state, "qa", None)
    return render(request, "qa.html", report=report, labels=qa_job.REPORTS, error=error)


@router.get("/qa/csv/{name}", response_model=None, dependencies=auth)
async def qa_csv(request: Request, name: str) -> Response:
    report = getattr(request.app.state, "qa", None)
    if not report or name not in report:
        return HTMLResponse("Geen rapport beschikbaar. Maak eerst een rapport.", 404)
    return Response(
        qa_job.to_csv(report[name]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )


# ---------- settings ----------
@router.get("/settings", response_class=HTMLResponse, dependencies=auth)
async def settings_page(request: Request) -> HTMLResponse:
    return render(request, "settings.html", config=_ctx(request).settings.masked(), result=None)


@router.post("/settings/test-notify", response_class=HTMLResponse, dependencies=auth)
async def settings_test_notify(
    request: Request, csrf_token_field: str = Form("", alias="csrf_token")
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    ok = await ctx.notifier.send_test()
    result = "Testmelding verstuurd." if ok else "Testmelding mislukt of meldingen staan uit."
    return render(request, "settings.html", config=ctx.settings.masked(), result=result)


@router.post("/settings/test-connections", response_class=HTMLResponse, dependencies=auth)
async def settings_test_connections(
    request: Request, csrf_token_field: str = Form("", alias="csrf_token")
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    lines = []
    try:
        lines.append(f"Whisparr: OK (versie {(await ctx.whisparr.system_status()).get('version')})")
    except Exception as exc:
        lines.append(f"Whisparr: mislukt ({type(exc).__name__})")
    try:
        lines.append(f"Stash: OK (versie {await ctx.stash.version()})")
    except Exception as exc:
        lines.append(
            f"Stash: mislukt ({exc})" if hasattr(exc, "status") else f"Stash: mislukt ({type(exc).__name__})"
        )
    meta = await metadata_reachable(ctx.settings.metadata_check_url)
    lines.append(f"Metadata-API: {'bereikbaar' if meta else 'onbereikbaar'}")
    return render(request, "settings.html", config=ctx.settings.masked(), result="\n".join(lines))
