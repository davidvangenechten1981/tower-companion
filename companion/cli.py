"""Command line interface: `companion serve|check|retention|qa|digest|hash-password|test-notify`."""

from __future__ import annotations

import argparse
import asyncio
import csv
import getpass
import sys
from typing import Any

from companion.auth import hash_password
from companion.clients.metadata import metadata_reachable
from companion.config import Settings, get_settings
from companion.context import Context
from companion.jobs import digest as digest_job
from companion.jobs import qa as qa_job
from companion.jobs import retention as retention_job
from companion.logging import setup_logging

EXPECTED_MOVIE_FIELDS = [
    "id",
    "title",
    "itemType",
    "stashId",
    "monitored",
    "added",
    "tags",
    "hasFile",
    "movieFile",
    "sizeOnDisk",
    "path",
]
EXPECTED_WEBHOOK_FIELDS = ["eventType", "movie", "release", "movieFile", "downloadClient", "downloadId"]
EXPECTED_SCENE_FIELDS = ["rating100", "play_count", "o_counter", "last_played_at", "created_at"]


def _out(line: str) -> None:
    print(line)


async def cmd_check(ctx: Context) -> int:
    """Test connections; show versions and which expected fields exist (names only)."""
    failed = False
    try:
        status = await ctx.whisparr.system_status()
        _out(f"Whisparr: OK (versie {status.get('version')})")
        movies = await ctx.whisparr.movies()
        if movies:
            keys = set(movies[0])
            for f in EXPECTED_MOVIE_FIELDS:
                _out(f"  /movie veld {f}: {'aanwezig' if f in keys else 'ONTBREEKT'}")
        else:
            _out("  /movie: geen items om velden te controleren")
    except Exception as exc:
        failed = True
        _out(f"Whisparr: mislukt ({type(exc).__name__})")
    try:
        _out(f"Stash: OK (versie {await ctx.stash.version()})")
        for f, ok in (await ctx.stash.probe_fields()).items():
            _out(f"  scene veld {f}: {'aanwezig' if ok else 'ONTBREEKT – Stash-versie?'}")
    except Exception as exc:
        failed = True
        _out(f"Stash: mislukt ({exc if hasattr(exc, 'status') else type(exc).__name__})")
    meta = await metadata_reachable(ctx.settings.metadata_check_url)
    _out(f"Metadata-API: {'bereikbaar' if meta else 'onbereikbaar'}")
    _out(f"Meldingskanaal: {ctx.settings.notify_type}")
    _out(
        "Verwachte webhook-velden (te controleren met een echte Test-event): "
        + ", ".join(EXPECTED_WEBHOOK_FIELDS)
    )
    _out("Verwachte Stash-scènevelden: " + ", ".join(EXPECTED_SCENE_FIELDS))
    return 1 if failed else 0


async def cmd_retention(ctx: Context, apply: bool, rule: str | None, yes: bool) -> int:
    rules, error = retention_job.load_rules(ctx.settings.rules_file)
    if rules is None:
        _out(error or "Bewaarregels uitgeschakeld")
        return 1
    report = await retention_job.build_report(ctx, rules)
    by_rule = report.by_rule()
    _out(f"Overgeslagen: {report.skipped_unlinked} zonder koppeling, {report.skipped_protected} beschermd")
    for r in rules.rules:
        if rule and r.name != rule:
            continue
        items = by_rule.get(r.name, [])
        _out(f"[{r.name}] actie={r.action} kandidaten={len(items)}")
        for c in items[:50]:
            _out(f"  - {c.movie_id}: {c.title}")
    if not apply:
        _out("Dry-run: er is niets uitgevoerd. Gebruik --apply --rule NAAM om uit te voeren.")
        return 0
    if not rule:
        _out("--apply vereist --rule NAAM")
        return 2
    count = len(by_rule.get(rule, []))
    if not yes:
        answer = input(f"{count} item(s) uitvoeren voor regel '{rule}'? Typ 'ja' om te bevestigen: ")
        if answer.strip().lower() != "ja":
            _out("Afgebroken.")
            return 1
    res = await retention_job.execute_rule(ctx, rules, rule, None, confirmed=True)
    _out(res.refused or f"Uitgevoerd: {res.done} gelukt, {res.failed} mislukt")
    return 1 if res.refused else 0


async def cmd_qa(ctx: Context, csv_path: str | None) -> int:
    report = await qa_job.run_qa(ctx)
    for key, label in qa_job.REPORTS.items():
        _out(f"{label}: {len(report[key])}")
    if csv_path:
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["rapport", "id", "titel", "pad"])
            for key, rows in report.items():
                for r in rows:
                    w.writerow(
                        [
                            key,
                            qa_job._csv_safe(r["id"]),
                            qa_job._csv_safe(r["title"]),
                            qa_job._csv_safe(r["path"]),
                        ]
                    )
        _out(f"CSV geschreven naar {csv_path}")
    return 0


async def cmd_digest(ctx: Context, send: bool) -> int:
    text = digest_job.build_digest(ctx)
    _out(text)
    if send:
        _out(
            "Verstuurd." if await digest_job.send_digest(ctx) else "Versturen mislukt of meldingen staan uit."
        )
    return 0


async def cmd_backup(ctx: Context) -> int:
    from companion.jobs import maintenance

    _out(f"Back-up gemaakt: {await maintenance.run_backup(ctx)}")
    return 0


async def cmd_test_notify(ctx: Context) -> int:
    ok = await ctx.notifier.send_test()
    _out("Testmelding verstuurd." if ok else "Testmelding mislukt of meldingen staan uit.")
    return 0 if ok else 1


def serve(settings: Settings) -> int:
    errors = settings.missing_for_serve()
    if errors:
        for e in errors:
            print(f"Fout: {e}", file=sys.stderr)
        print("Controleer je omgevingsvariabelen (zie .env.example).", file=sys.stderr)
        return 2
    import uvicorn

    from companion.main import create_app

    uvicorn.run(create_app(settings), host="0.0.0.0", port=8000, log_config=None)  # noqa: S104
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="companion")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    sub.add_parser("check")
    p_ret = sub.add_parser("retention")
    p_ret.add_argument("--apply", action="store_true")
    p_ret.add_argument("--rule")
    p_ret.add_argument("--yes", action="store_true")
    p_qa = sub.add_parser("qa")
    p_qa.add_argument("--csv")
    p_dg = sub.add_parser("digest")
    p_dg.add_argument("--send", action="store_true")
    sub.add_parser("hash-password")
    sub.add_parser("test-notify")
    sub.add_parser("backup")
    args = parser.parse_args(argv)

    if args.cmd == "hash-password":
        pw = getpass.getpass("Wachtwoord: ")
        if pw != getpass.getpass("Herhaal wachtwoord: "):
            print("Wachtwoorden komen niet overeen.", file=sys.stderr)
            return 1
        print(hash_password(pw))
        return 0

    settings = get_settings()
    if args.cmd == "serve":
        return serve(settings)
    setup_logging(settings.log_level, settings.secrets())
    ctx = Context.build(settings)
    runners: dict[str, Any] = {
        "check": lambda: cmd_check(ctx),
        "retention": lambda: cmd_retention(ctx, args.apply, args.rule, args.yes),
        "qa": lambda: cmd_qa(ctx, args.csv),
        "digest": lambda: cmd_digest(ctx, args.send),
        "test-notify": lambda: cmd_test_notify(ctx),
        "backup": lambda: cmd_backup(ctx),
    }
    return int(asyncio.run(runners[args.cmd]()))


if __name__ == "__main__":
    raise SystemExit(main())
