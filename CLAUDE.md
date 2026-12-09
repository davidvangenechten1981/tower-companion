# tower-companion

Private companion-app (FastAPI, Python 3.12) naast Whisparr v3 en Stash op Unraid-server Tower.
Functies: webhook-ontvanger, statuspagina + digest, ketenwaakhond, bewaarregels, match-QA.
Zie `SPEC.md` voor scope, datamodel en fasen. UI/README/meldingen in het Nederlands; code, identifiers en commentaar in het Engels.

## Commando's
- Tests: `pytest -q`
- Lint: `ruff check . && ruff format --check .`
- Types: `mypy companion`
- Lokaal draaien: `docker compose up --build`

## Privacyregels (niet onderhandelbaar)
1. Geen integratie met Plex, Tautulli, Seerr, Bazarr, Homepage, Homarr, de Tower-bot of de Discordserver "Tower".
2. Meldingen: standaard alleen tellingen/statussen, nooit titels/performers/studio's/bestandsnamen (tenzij `NOTIFY_INCLUDE_TITLES=true`).
3. Logs: alleen id's, event-types, tellingen, foutcodes. Nooit titels, performers, paden of API-sleutels (log-filter + test).
4. Testfixtures zijn synthetisch ("Test Scene 001", "Studio A", "Performer A"). Nooit echte data ophalen.
5. Nooit `.env` lezen. Geen calls naar Tower (192.168.0.213) tenzij David het expliciet vraagt; dan alleen GET op system/status, health, queue/status, diskspace, statistics, /docs.
6. Neutrale naamgeving: "tower-companion" / "Companion"; "whisparr" alleen in config en code. UI achter login; open endpoints alleen `/healthz` en de webhook (geheim).

## Technische noties
- Whisparr = `/api/v3`, header `X-Api-Key`; een scène is een `movie`-record met `itemType == "scene"` (case-insensitive vergelijken).
- Stash = `/graphql`, header `ApiKey`.
- Schrijvende calls (unmonitor/delete) alleen achter dry-run/`--apply` + bevestiging; elke actie in de `actions`-tabel.
- Onzekere API-velden: tolerant lezen met `.get()`, nooit gokken; zet het punt in "Te verifiëren op Tower" in `SPEC.md`.
- Werk fase per fase: eerst tests, dan code; sluit af met `pytest -q` + `ruff check .`, commit, en stop tot David "volgende fase" zegt.
- Gebruik context7 voor actuele docs (FastAPI, httpx, APScheduler, Jinja2, pydantic-settings, respx).

## Aanvulling
- Meldingen lopen via `Notifier` (outbox, stille uren, bundelen); stuur nooit direct via httpx buiten `notify.py`.
- Nieuwe instelling? Voeg toe aan `Settings`, `.env.example` en draai `python scripts/gen_unraid_template.py` (test bewaakt dit).
- Nieuwe schrijvende actie? Altijd achter dry-run + bevestiging, loggen in `actions`, en CSRF + audit in de UI.
