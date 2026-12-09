"""Web UI (Jinja2 + HTMX). Everything except /login requires a session."""

from __future__ import annotations

import csv
import hmac
import io
import json
import logging
import re
from datetime import timedelta
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from companion.auth import (
    csrf_token,
    csrf_valid,
    new_totp_secret,
    require_login,
    totp_uri,
    verify_password,
    verify_totp,
)
from companion.auth import hash_password as make_hash
from companion.clients.metadata import metadata_reachable
from companion.context import Context
from companion.db import utcnow
from companion.jobs import insights, setupcheck
from companion.jobs import maintenance as maintenance_job
from companion.jobs import qa as qa_job
from companion.jobs import retention as retention_job
from companion.jobs.registry import JOBS
from companion.routes import webhook as webhook_routes

log = logging.getLogger(__name__)
templates = Jinja2Templates(directory=str(Path(__file__).parent.parent / "templates"))
router = APIRouter()
auth = [Depends(require_login)]


def _ctx(request: Request) -> Context:
    return request.app.state.ctx  # type: ignore[no-any-return]


def _client(request: Request) -> str:
    return request.client.host if request.client else "onbekend"


def audit(request: Request, kind: str, detail: str = "") -> None:
    _ctx(request).db.audit_add(kind, detail, _client(request))


def render(request: Request, name: str, **data: Any) -> HTMLResponse:
    data["csrf"] = csrf_token(request)
    data["user"] = request.session.get("user")
    return templates.TemplateResponse(request, name, data)


def forbidden() -> Response:
    return HTMLResponse("Ongeldig of verlopen formulier. Vernieuw de pagina en probeer opnieuw.", 400)


def effective_hash(ctx: Context) -> str:
    """A password changed in the UI overrides the one from the environment."""
    return str(ctx.db.kv_get("ui_password_hash") or ctx.settings.ui_password_hash)


# ---------- login ----------
@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    return render(request, "login.html", error=None)


@router.post("/login", response_model=None)
async def login(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    totp: str = Form(""),
    csrf_token_field: str = Form("", alias="csrf_token"),
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    limiter = request.app.state.limiter
    client = _client(request)
    if limiter.blocked(client):
        return render(request, "login.html", error="Te veel pogingen. Probeer het over 5 minuten opnieuw.")
    user_ok = hmac.compare_digest(username.encode(), ctx.settings.ui_username.encode())
    pass_ok = verify_password(password, effective_hash(ctx))
    secret = ctx.db.kv_get("totp_secret") if ctx.db.kv_get("totp_enabled") else None
    totp_ok = True if not secret else verify_totp(str(secret), totp)
    if user_ok and pass_ok and totp_ok:
        limiter.success(client)
        csrf = request.session.get("csrf")
        request.session.clear()
        request.session["csrf"] = csrf
        request.session["user"] = ctx.settings.ui_username
        audit(request, "login", "geslaagd")
        return RedirectResponse("/", status_code=303)
    limiter.fail(client)
    audit(request, "login", "mislukt")
    log.warning("mislukte login")
    return render(request, "login.html", error="Onjuiste gegevens.")


@router.post("/logout", response_model=None)
async def logout(request: Request, csrf_token_field: str = Form("", alias="csrf_token")) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    audit(request, "logout")
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---------- security (password, 2FA) ----------
@router.get("/security", response_class=HTMLResponse, dependencies=auth)
async def security_page(request: Request) -> HTMLResponse:
    ctx = _ctx(request)
    enabled = bool(ctx.db.kv_get("totp_enabled"))
    pending = request.session.get("totp_pending")
    if not enabled and not pending:
        pending = new_totp_secret()
        request.session["totp_pending"] = pending
    return render(
        request,
        "security.html",
        enabled=enabled,
        message=None,
        pending=None if enabled else pending,
        uri=None if enabled else totp_uri(str(pending), ctx.settings.ui_username),
    )


@router.post("/security/password", response_class=HTMLResponse, dependencies=auth)
async def change_password(
    request: Request,
    current: str = Form(""),
    new: str = Form(""),
    repeat: str = Form(""),
    csrf_token_field: str = Form("", alias="csrf_token"),
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    if not verify_password(current, effective_hash(ctx)):
        msg = "Huidig wachtwoord klopt niet."
    elif new != repeat:
        msg = "De nieuwe wachtwoorden komen niet overeen."
    elif len(new) < 10:
        msg = "Kies een wachtwoord van minstens 10 tekens."
    else:
        ctx.db.kv_set("ui_password_hash", make_hash(new))
        audit(request, "wachtwoord", "gewijzigd")
        msg = "Wachtwoord gewijzigd."
    return render(request, "message.html", message=msg, back="/security")


@router.post("/security/totp/enable", response_class=HTMLResponse, dependencies=auth)
async def totp_enable(
    request: Request, code: str = Form(""), csrf_token_field: str = Form("", alias="csrf_token")
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    pending = request.session.get("totp_pending")
    if pending and verify_totp(str(pending), code):
        ctx.db.kv_set("totp_secret", pending)
        ctx.db.kv_set("totp_enabled", True)
        request.session.pop("totp_pending", None)
        audit(request, "2fa", "ingeschakeld")
        msg = "Tweestapsverificatie is ingeschakeld."
    else:
        msg = "Code klopt niet. Controleer de tijd op je telefoon en probeer opnieuw."
    return render(request, "message.html", message=msg, back="/security")


@router.post("/security/totp/disable", response_class=HTMLResponse, dependencies=auth)
async def totp_disable(
    request: Request,
    password: str = Form(""),
    code: str = Form(""),
    csrf_token_field: str = Form("", alias="csrf_token"),
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    secret = ctx.db.kv_get("totp_secret")
    if secret and verify_password(password, effective_hash(ctx)) and verify_totp(str(secret), code):
        ctx.db.kv_set("totp_enabled", False)
        request.session.pop("totp_pending", None)
        audit(request, "2fa", "uitgeschakeld")
        msg = "Tweestapsverificatie is uitgeschakeld."
    else:
        msg = "Wachtwoord of code klopt niet."
    return render(request, "message.html", message=msg, back="/security")


@router.get("/audit", response_class=HTMLResponse, dependencies=auth)
async def audit_page(request: Request) -> HTMLResponse:
    return render(request, "audit.html", rows=_ctx(request).db.audit_list(300))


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
        "sab": snap.get("sab"),
        "prowlarr": snap.get("prowlarr"),
        "queue_chart": _chart([h.get("whisparr", {}).get("queue_total") for h in history]),
        "disk_chart": _chart([h.get("whisparr", {}).get("free_gb") for h in history]),
        "open_alerts": len(ctx.db.open_alerts()),
        "forecast": insights.forecast_disk(history),
        "outbox": ctx.db.outbox_count(),
    }


@router.get("/", response_class=HTMLResponse, dependencies=auth)
async def dashboard(request: Request) -> HTMLResponse:
    return render(request, "dashboard.html", **_tiles_data(_ctx(request)))


@router.get("/ui/tiles", response_class=HTMLResponse, dependencies=auth)
async def tiles(request: Request) -> HTMLResponse:
    return render(request, "_tiles.html", **_tiles_data(_ctx(request)))


# ---------- stats and storage ----------
def _bars(days: list[dict[str, Any]], width: int = 560, height: int = 120) -> list[dict[str, Any]]:
    peak = max([d["grabs"] for d in days] + [d["imports"] for d in days] + [1])
    slot = width / max(len(days), 1)
    bars = []
    for i, d in enumerate(days):
        for j, key in enumerate(("grabs", "imports")):
            h = d[key] / peak * (height - 16)
            bars.append(
                {
                    "x": round(i * slot + j * slot * 0.4 + slot * 0.1, 1),
                    "w": round(slot * 0.38, 1),
                    "y": round(height - 14 - h, 1),
                    "h": round(h, 1),
                    "kind": key,
                }
            )
    return bars


@router.get("/stats", response_class=HTMLResponse, dependencies=auth)
async def stats_page(request: Request) -> HTMLResponse:
    ctx = _ctx(request)
    since = utcnow() - timedelta(days=30)
    times = insights.import_times(ctx.db, since)
    days = insights.daily_counts(ctx.db, 14)
    return render(
        request,
        "stats.html",
        summary=insights.import_time_summary(times),
        slowest=sorted(times, key=lambda t: -t["hours"])[:10],
        days=days,
        bars=_bars(days),
        forecast=insights.forecast_disk(ctx.db.snapshots_since(utcnow() - timedelta(days=7))),
    )


@router.get("/storage", response_class=HTMLResponse, dependencies=auth)
async def storage_page(request: Request, run: int = 0) -> HTMLResponse:
    ctx = _ctx(request)
    error = None
    if run:
        try:
            s = ctx.settings
            request.app.state.storage = insights.build_storage(
                await ctx.whisparr.movies(),
                await ctx.stash.all_scenes(extended=True),
                await ctx.whisparr.tags(),
                s.path_map_whisparr,
                s.path_map_stash,
            )
        except Exception as exc:
            error = f"Rapport maken mislukt ({type(exc).__name__})"
    return render(request, "storage.html", data=getattr(request.app.state, "storage", None), error=error)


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
    audit(request, "melding genegeerd", str(alert_id))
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


@router.get("/events/csv", response_model=None, dependencies=auth)
async def events_csv(request: Request, type: str = "") -> Response:
    rows = _ctx(request).db.list_events(type or None, 5000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["tijd", "type", "item", "download", "stashdb", "upgrade"])
    for e in rows:
        w.writerow(
            [
                e["received_at"],
                e["event_type"],
                e["movie_id"] or "",
                e["download_id"] or "",
                "ja" if e["has_stash_id"] else "nee",
                "ja" if e["is_upgrade"] else "",
            ]
        )
    return Response(
        buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="events.csv"'},
    )


@router.post("/events/{event_id}/replay", response_class=HTMLResponse, dependencies=auth)
async def event_replay(
    request: Request,
    event_id: int,
    background: BackgroundTasks,
    csrf_token_field: str = Form("", alias="csrf_token"),
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ctx = _ctx(request)
    event = ctx.db.get_event(event_id)
    if not event or not event["raw_payload"]:
        msg = "Opnieuw verwerken kan alleen met STORE_RAW_PAYLOADS=true (geen ruwe payload bewaard)."
    else:
        payload = json.loads(event["raw_payload"])
        await webhook_routes._notify(ctx, event["event_type"], payload)
        audit(request, "event opnieuw verwerkt", str(event_id))
        msg = "Event opnieuw verwerkt: de melding is opnieuw aangeboden."
    return render(request, "message.html", message=msg, back="/events")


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
        quarantine=len(ctx.db.quarantine_all()),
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
    audit(request, "bewaarregel uitgevoerd", f"{rule}: {res.done} gelukt, {res.failed} mislukt")
    msg = res.refused or f"Uitgevoerd: {res.done} gelukt, {res.failed} mislukt."
    return render(request, "message.html", message=msg)


@router.post("/retention/undo/{action_id}", response_class=HTMLResponse, dependencies=auth)
async def retention_undo(
    request: Request,
    action_id: int,
    confirm: str = Form(""),
    csrf_token_field: str = Form("", alias="csrf_token"),
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    if confirm != "yes":
        return render(request, "message.html", message="Bevestiging ontbreekt; er is niets gedaan.")
    msg = await retention_job.undo_action(_ctx(request), action_id)
    audit(request, "actie ongedaan gemaakt", str(action_id))
    return render(request, "message.html", message=msg)


EXAMPLE_RULES = Path(__file__).parent.parent.parent / "rules.example.yaml"


@router.get("/retention/edit", response_class=HTMLResponse, dependencies=auth)
async def retention_edit(request: Request) -> HTMLResponse:
    path = Path(_ctx(request).settings.rules_file)
    if path.exists():
        text = path.read_text(encoding="utf-8")
    elif EXAMPLE_RULES.exists():
        text = EXAMPLE_RULES.read_text(encoding="utf-8")
    else:
        text = "dry_run: true\nrules: []\n"
    return render(request, "retention_edit.html", text=text, error=None, saved=False)


@router.post("/retention/edit", response_class=HTMLResponse, dependencies=auth)
async def retention_edit_save(
    request: Request, text: str = Form(""), csrf_token_field: str = Form("", alias="csrf_token")
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    error = retention_job.save_rules_text(_ctx(request).settings.rules_file, text.replace("\r\n", "\n"))
    if error is None:
        audit(request, "rules.yaml opgeslagen")
    return render(request, "retention_edit.html", text=text, error=error, saved=error is None)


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


# ---------- setup wizard ----------
@router.get("/setup", response_class=HTMLResponse, dependencies=auth)
async def setup_page(request: Request) -> HTMLResponse:
    checks = await setupcheck.run_setup_checks(_ctx(request))
    return render(request, "setup.html", checks=checks, failed=any(c.status == "fail" for c in checks))


# ---------- settings, jobs, backups ----------
def _settings_ctx(request: Request, result: str | None = None) -> dict[str, Any]:
    ctx = _ctx(request)
    return {
        "config": ctx.settings.masked(),
        "result": result,
        "jobs": [(k, v[0]) for k, v in JOBS.items()],
        "backups": [p.name for p in maintenance_job.list_backups(ctx)],
        "outbox": ctx.db.outbox_count(),
    }


@router.get("/settings", response_class=HTMLResponse, dependencies=auth)
async def settings_page(request: Request) -> HTMLResponse:
    return render(request, "settings.html", **_settings_ctx(request))


@router.post("/settings/test-notify", response_class=HTMLResponse, dependencies=auth)
async def settings_test_notify(
    request: Request, csrf_token_field: str = Form("", alias="csrf_token")
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    ok = await _ctx(request).notifier.send_test()
    result = "Testmelding verstuurd." if ok else "Testmelding mislukt of meldingen staan uit."
    return render(request, "settings.html", **_settings_ctx(request, result))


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
        lines.append(f"Stash: mislukt ({exc if hasattr(exc, 'status') else type(exc).__name__})")
    meta = await metadata_reachable(ctx.settings.metadata_check_url)
    lines.append(f"Metadata-API: {'bereikbaar' if meta else 'onbereikbaar'}")
    if ctx.sab:
        try:
            lines.append(f"SABnzbd: OK (versie {await ctx.sab.version()})")
        except Exception as exc:
            lines.append(f"SABnzbd: mislukt ({type(exc).__name__})")
    if ctx.prowlarr:
        try:
            lines.append(f"Prowlarr: OK (versie {await ctx.prowlarr.version()})")
        except Exception as exc:
            lines.append(f"Prowlarr: mislukt ({type(exc).__name__})")
    return render(request, "settings.html", **_settings_ctx(request, "\n".join(lines)))


@router.post("/jobs/run/{name}", response_class=HTMLResponse, dependencies=auth)
async def run_job(
    request: Request, name: str, csrf_token_field: str = Form("", alias="csrf_token")
) -> Response:
    if not csrf_valid(request, csrf_token_field):
        return forbidden()
    if name not in JOBS:
        return HTMLResponse("Onbekende taak.", 404)
    label, fn = JOBS[name]
    try:
        await fn(_ctx(request))
        result = f"{label}: klaar."
    except Exception as exc:
        result = f"{label}: mislukt ({type(exc).__name__})."
    audit(request, "taak handmatig gestart", name)
    return render(request, "settings.html", **_settings_ctx(request, result))


BACKUP_RE = re.compile(r"^companion-\d{8}-\d{6}\.db$")


@router.get("/backups/{name}", response_model=None, dependencies=auth)
async def backup_download(request: Request, name: str) -> Response:
    ctx = _ctx(request)
    if not BACKUP_RE.match(name):
        return HTMLResponse("Niet gevonden.", 404)
    path = maintenance_job.backup_dir(ctx) / name
    if not path.is_file():
        return HTMLResponse("Niet gevonden.", 404)
    audit(request, "back-up gedownload", name)
    return FileResponse(path, filename=name, media_type="application/octet-stream")
