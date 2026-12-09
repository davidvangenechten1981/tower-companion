"""First-run checklist ("installatiecontrole")."""

from __future__ import annotations

from dataclasses import dataclass

from companion.clients.metadata import metadata_reachable
from companion.context import Context
from companion.jobs import retention
from companion.linking import map_path, movie_file_path


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail
    detail: str


async def run_setup_checks(ctx: Context) -> list[Check]:
    s = ctx.settings
    out: list[Check] = []
    missing = s.missing_for_serve()
    out.append(
        Check(
            "Configuratie",
            "fail" if missing else "ok",
            "; ".join(missing) or "Alle verplichte instellingen zijn ingevuld",
        )
    )

    movies: list[dict[str, object]] = []
    try:
        out.append(
            Check(
                "Whisparr", "ok", f"Verbonden, versie {(await ctx.whisparr.system_status()).get('version')}"
            )
        )
        movies = await ctx.whisparr.movies()
    except Exception as exc:
        out.append(
            Check(
                "Whisparr",
                "fail",
                f"Geen verbinding ({type(exc).__name__}). Controleer WHISPARR_URL en de API-sleutel.",
            )
        )
    try:
        out.append(Check("Stash", "ok", f"Verbonden, versie {await ctx.stash.version()}"))
    except Exception as exc:
        out.append(
            Check(
                "Stash",
                "fail",
                f"Geen verbinding ({type(exc).__name__}). Controleer STASH_URL en de API-sleutel.",
            )
        )

    # Path mapping sanity check on a handful of real files.
    sample = [m for m in movies if m.get("movieFile") or m.get("hasFile")][:5]
    if sample:
        found = 0
        tried = 0
        for m in sample:
            raw = movie_file_path(m)
            if not raw:
                continue
            tried += 1
            try:
                if await ctx.stash.scene_exists_by_path(map_path(raw, s.path_map_whisparr, s.path_map_stash)):
                    found += 1
            except Exception:
                tried -= 1
        if tried:
            out.append(
                Check(
                    "Padmapping",
                    "ok" if found == tried else ("warn" if found else "fail"),
                    f"{found} van {tried} gecontroleerde bestanden gevonden in Stash. "
                    "Controleer PATH_MAP_WHISPARR en PATH_MAP_STASH als dit niet klopt.",
                )
            )
    else:
        out.append(Check("Padmapping", "warn", "Nog geen bestanden om te controleren."))

    meta = await metadata_reachable(s.metadata_check_url)
    out.append(Check("Metadata-API", "ok" if meta else "warn", "Bereikbaar" if meta else "Niet bereikbaar"))
    if ctx.sab:
        try:
            out.append(Check("SABnzbd", "ok", f"Verbonden, versie {await ctx.sab.version()}"))
        except Exception as exc:
            out.append(Check("SABnzbd", "fail", f"Geen verbinding ({type(exc).__name__})"))
    if ctx.prowlarr:
        try:
            out.append(Check("Prowlarr", "ok", f"Verbonden, versie {await ctx.prowlarr.version()}"))
        except Exception as exc:
            out.append(Check("Prowlarr", "fail", f"Geen verbinding ({type(exc).__name__})"))

    channels = [c for c in ctx.notifier.channels() if c.active]
    out.append(
        Check(
            "Meldingen",
            "ok" if channels else "warn",
            f"{len(channels)} kanaal/kanalen ingesteld"
            if channels
            else "Geen meldingskanaal ingesteld (NOTIFY_TYPE=none)",
        )
    )
    count = ctx.db.count_events()
    out.append(
        Check(
            "Webhook",
            "ok" if count else "warn",
            f"{count} event(s) ontvangen"
            if count
            else "Nog geen events ontvangen: stel de webhook in Whisparr in en klik op Test",
        )
    )
    rules, err = retention.load_rules(s.rules_file)
    out.append(
        Check(
            "Bewaarregels",
            "ok" if rules else "warn",
            f"{len(rules.rules)} regel(s) geladen" if rules else (err or ""),
        )
    )
    out.append(
        Check(
            "Metingen",
            "ok" if ctx.db.latest_snapshot() else "warn",
            "De collector heeft gedraaid"
            if ctx.db.latest_snapshot()
            else "Nog geen meting: gebruik Instellingen → Nu uitvoeren → Meting",
        )
    )
    return out
