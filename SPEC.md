# SPEC – tower-companion

Status: **fasen 1–7 gebouwd** (zie §11). Niet getest tegen een echte Whisparr/Stash; Docker-build en Unraid-import zijn nog niet geprobeerd (geen Docker op de ontwikkelmachine).

## 1. Doel

Eén Docker-container op Tower (Unraid) die naast Whisparr v3 en Stash draait en vijf dingen doet die bestaande tools niet doen:

| # | Functie | Samenvatting |
|---|---|---|
| A | Webhook-ontvanger | Whisparr-events opslaan, privémeldingen sturen |
| B | Statuspagina + digest | Wachtrij, ontbrekend, cutoff, schijfruimte, health, Stash, metadata-API; dagelijkse tellingen-digest |
| C | Ketenwaakhond | Vastgelopen grab → import → Stash, health, uitval `api.whisparr.com` |
| D | Bewaarregels | Op basis van Stash-kijkdata kandidaten unmonitoren/verwijderen; dry-run standaard |
| E | Match-QA | Items zonder StashDB-koppeling en verschillen tussen Whisparr en Stash |

**Buiten scope:** aanvragen/ontdekken, speler, zoeken naar ontbrekende items, wachtrij opruimen, importbrug naar Stash, v2-migratie.

## 2. Privacy (harde eisen)

1. Geen integratie met Plex, Tautulli, Seerr, Bazarr, Homepage, Homarr, Tower-bot, Discordserver "Tower".
2. Meldingen: alleen tellingen/statussen; titels alleen met `NOTIFY_INCLUDE_TITLES=true`. Kanaal (ntfy/Pushover/privé-Discord/webhook) kiest David zelf.
3. Logs: alleen id's, event-types, tellingen, foutcodes. Log-filter maskeert gevoelige velden (title, performers, studio, path, filename, api keys, tokens, wachtwoorden); getest in `test_logging_privacy.py`.
4. Fixtures synthetisch; nooit echte data.
5. Claude Code leest nooit `.env` en roept Tower niet aan, behalve op expliciet verzoek (alleen GET op system/status, health, queue/status, diskspace, statistics, /docs).
6. UI achter login; open: `/healthz` en `/webhook/whisparr` (geheim).
7. Neutrale naamgeving ("tower-companion", "Companion"); "whisparr" alleen in config/code.
8. Schrijvende acties standaard dry-run; uitvoeren alleen met UI-bevestiging of `--apply`; elke actie gelogd in `actions`.

## 3. Architectuur

- **Eén proces**: FastAPI + uvicorn; `lifespan` start APScheduler (AsyncIOScheduler) en opent SQLite.
- **Clients** (`companion/clients/`): httpx async, timeout 10 s, 3 retries met backoff op netwerkfouten en 5xx. Lezen altijd met `.get()`.
  - `whisparr.py`: `/api/v3`, `X-Api-Key`.
  - `stash.py`: GraphQL, `ApiKey`.
  - `metadata.py`: bereikbaarheid `METADATA_CHECK_URL` (antwoord < 500 binnen 10 s = bereikbaar).
- **Jobs** (`companion/jobs/`): collector (10 min), watchdog (15 min), digest (dagelijks `DIGEST_TIME`), retention (wekelijks cron, alleen dry-run rapport), qa (wekelijks + op aanvraag), opruiming snapshots.
- **Notify** (`notify.py`): `none|ntfy|pushover|discord|webhook`, niveaus info/warning/critical, `NOTIFY_MIN_LEVEL`, deduplicatie via `alerts`-tabel (sleutel = type + onderwerp-id, cooldown `ALERT_COOLDOWN_MINUTES`), "opgelost"-melding.
- **Routes**: `webhook.py` (POST `/webhook/whisparr`, antwoord < 1 s, notificatie in achtergrondtaak), `ui.py` (Jinja2 + HTMX, lokaal), `api.py` (HTMX-fragmenten), `/healthz`.
- **Auth**: één gebruiker, bcrypt/argon2-hash uit env, `SessionMiddleware` (itsdangerous), CSRF-token op POST, login rate-limit (5 fouten → 5 min blok, in-memory). Webhook: geheim als basic-auth-wachtwoord óf `?token=`, `hmac.compare_digest`, 401 zonder details.
- **Koppeling Whisparr ↔ Stash**: primair op bestandspad via `PATH_MAP_WHISPARR` → `PATH_MAP_STASH` (prefix vervangen, slashes normaliseren, Unicode NFC, case-sensitive); secundair `movie.stashId` ↔ `stash_ids[].stash_id` (endpoint bevat `stashdb.org`).
- **CLI** (`cli.py`): `serve`, `check`, `retention [--apply --rule --yes]`, `qa [--csv]`, `digest [--send]`, `hash-password`, `test-notify`.
- **Config**: pydantic-settings (env) + `rules.yaml` (pydantic-gevalideerd; ongeldig = bewaarfunctie uit + melding in UI, app draait door). Ontbrekende verplichte waarde → nette Nederlandse foutmelding, geen stacktrace.

Tech: Python 3.12, FastAPI, httpx, APScheduler 3.x, SQLite (`/config/companion.db`), Jinja2 + HTMX (lokaal in `static/`), pytest + pytest-asyncio + respx, ruff, mypy strict op `companion/`, image `python:3.12-slim`, user 99:100.

## 4. Datamodel (SQLite, migraties via `schema_version`)

| Tabel | Kolommen (kern) |
|---|---|
| `schema_version` | `version` |
| `events` | `id`, `received_at`, `event_type`, `movie_id`, `download_id`, `has_stash_id` (bool), `is_upgrade` (bool), `raw_payload` (alleen bij `STORE_RAW_PAYLOADS=true`) |
| `snapshots` | `id`, `taken_at`, `data` (JSON, alleen tellingen/statussen/versies/bereikbaarheid per bron) |
| `alerts` | `id`, `key` (type+onderwerp), `type`, `level`, `subject_id`, `first_seen`, `last_seen`, `last_notified`, `resolved_at`, `ignored` (bool), `detail` (geen titels) |
| `actions` | `id`, `executed_at`, `rule`, `movie_id`, `action`, `title` (alleen bij `STORE_TITLES_IN_ACTIONS=true`), `result`, `http_status` |
| `kv` | `key`, `value` (bv. laatst geziene versies, teller mislukte checks) |

## 5. Functies – kerngedrag

- **Collector**: parallel system/status, health, queue/status, wanted/missing + cutoff (`totalRecords`), diskspace, statistics, Stash-versie + jobQueue, metadata-check; fouten per bron apart; één snapshot-rij; retentie `SNAPSHOT_RETENTION_DAYS`.
- **Waakhond** (15 min): vastgelopen grab (`STUCK_GRAB_HOURS`), wachtrij-items met problemen (`STUCK_QUEUE_HOURS`), import niet in Stash (`STASH_LAG_HOURS`, alleen als Stash bereikbaar), nieuwe health-items, schijfruimte < `DISK_FREE_MIN_GB`, metadata-API onbereikbaar (`METADATA_FAIL_THRESHOLD`), Whisparr/Stash onbereikbaar na 3 mislukte collector-runs, versiewijziging. Elke regel: trigger + "opgelost".
- **Digest**: één bericht met alleen tellingen (imports/upgrades 24 u, grabs, wachtrij, ontbrekend, cutoff, vrije ruimte, health, open waarschuwingen, Stash-scènes totaal/zonder StashDB-ID, metadata-status).
- **Bewaarregels**: `rules.yaml` met `dry_run`, `schedule`, `protect_tags`, `rules[]`; voorwaarden AND binnen regel, eerste matchende regel wint; items zonder Stash-koppeling overgeslagen en geteld; acties `unmonitor` (`PUT /movie/editor`) en `delete` (`DELETE /movie/{id}?deleteFiles=true&addImportExclusion=…`); max `RETENTION_MAX_ACTIONS_PER_RUN` (25); uitvoeren met tweede bevestiging (UI-dialoog met aantal / `--apply` + `--yes`).
- **Match-QA**: 5 rapporten (zonder `stashId`; Stash-scènes zonder StashDB-id; in Whisparr niet in Stash; in Stash-map niet in Whisparr; id-verschillen); UI + CSV; digest alleen tellingen.

## 6. UI

`/login`, `/` (dashboard, HTMX 30 s, inline-SVG grafiek 7 dagen), `/alerts`, `/events` (laatste 500, filter), `/retention`, `/qa`, `/settings` (gemaskeerde config, testmelding, verbindingstest). Donker, responsive, geen CDN/externe fonts, titel "Companion".

## 7. Fasen

| Fase | Inhoud | Klaar wanneer |
|---|---|---|
| 1 Skelet | pyproject, structuur, config, logging + privacyfilter, SQLite + migraties, `/healthz`, `companion check` (gemockt), Dockerfile, compose, CLAUDE.md, `.claude/settings.json` | `docker compose up --build` start, `/healthz` 200, privacytest groen |
| 2 Webhook + meldingen | webhook, events, notify (alle types), dedup, `test-notify` | Test/Grab/Download/Health opgeslagen; 401 bij fout geheim; geen titels in meldingen |
| 3 Collector/waakhond/digest | clients, scheduler, snapshots, alle waakhondregels, digest | respx-test per regel (trigger + opgelost); digest-tekst getest |
| 4 Web-UI | login, dashboard, alerts, events, settings, HTMX | Zonder login → redirect; CSRF actief; werkt op gsm-breedte |
| 5 Bewaarregels | model, evaluatie, dry-run, uitvoeren, `actions`, CLI | Tests per voorwaarde, protect_tags, ongekoppeld, max-acties, dry-run nooit PUT/DELETE |
| 6 Match-QA | 5 rapporten, UI, CSV, CLI | Tests op synthetische sets met bekende verschillen |
| 7 Deploy & docs | Unraid-XML, GH Actions → privé GHCR, NL-README, contracttest | Template importeerbaar; README stap voor stap |

Werkwijze per fase: tests eerst, dan code; afsluiten met `pytest -q` + `ruff check .`, commit, stop tot "volgende fase".

## 8. Onzekere velden / aannames

| Veld / aanname | Aanpak |
|---|---|
| `movie.itemType` exacte waarde en hoofdletters | case-insensitive vergelijken |
| `movie.stashId` aanwezig in `GET /movie`? (of alleen webhook) | `.get()`; pad-koppeling is primair |
| `movie.movieFile.path` vs `movie.path` + bestandsnaam | beide proberen |
| `GET /statistics` bestaat | optioneel; ontbreken is geen fout |
| `GET /movie?page=` bestaat | anders in één keer ophalen |
| Queue-velden `trackedDownloadStatus/State` | `.get()` |
| Stash `play_count`, `last_played_at`, `rating100`, `o_counter` per versie anders | duidelijke fout "veld X niet gevonden – Stash-versie?"; `check` rapporteert |
| Webhook-payloadvelden per event | onbekende types → `unknown`, nooit crashen |

## 9. Te verifiëren op Tower (bijhouden)

- [ ] Bestaat `{WHISPARR_URL}/docs` met OpenAPI-spec? → opslaan als `openapi/whisparr-v3.json` (voedt contracttest).
- [ ] Exacte `itemType`-waarde; zit `stashId` in `GET /movie`? (Whisparr 3.6.5.1886: `stashId` en alle overige verwachte `/movie`-velden aanwezig; waarde van `itemType` nog niet bevestigd.)
- [ ] Bestaat `PUT /movie/editor` in v3 en accepteert het `monitored`?
- [ ] Stash-veldnamen `play_count`, `last_played_at`, `rating100` in jouw versie.
- [ ] Pad van de Whisparr-bibliotheek in de Stash-container (`PATH_MAP_STASH`).
- [ ] Doet Stashboard al iets van §7.4 (bewaarregels) of §7.5 (QA)? Zo ja: die functie schrappen.

## 10. Opmerkingen bij de opdracht (ter beoordeling)

1. **Deny-regels zijn beperkt:** `Read(./.env)` blokkeert alleen de Read-tool, niet `cat .env` via Bash; `Bash(curl *192.168.0.213*)` blokkeert niet `python -c`/`wget`. Ik houd me aan de regel, maar de settings zijn geen harde garantie. Ik kan extra `Bash(cat *.env*)`-denies toevoegen.
2. **Stop-hook:** `pytest -q && ruff check .` draait bij élke beurt-einde, ook in fase 1 waar nog geen tests bestaan (faalt dan). Voorstel: hook pas toevoegen zodra de eerste test bestaat, of `pytest -q || [ $? -eq 5 ]` gebruiken.
3. **Webhook-auth:** Whisparr stuurt basic auth met gebruikersnaam + wachtwoord; alleen het wachtwoord wordt gecontroleerd, de gebruikersnaam wordt genegeerd.
4. **Rate-limit login** is in-memory en reset bij herstart (acceptabel voor LAN).
5. **Image in privé GHCR:** de Unraid-template kan niet zonder voorafgaande `docker login ghcr.io` pullen (staat in de README-planning).
6. **Context7:** gebruik ik zodra de MCP-server beschikbaar is; zo niet, meld ik dat en val ik terug op officiële docs via web.

## 11. Uitvoeringsnotities (na bouw)

- Extra instelling: `DISK_PATH` (optioneel) om de rootfolder-schijf te kiezen; leeg = kleinste vrije ruimte over alle `diskspace`-items.
- `NOTIFY_MIN_LEVEL=warning` (standaard) onderdrukt info-meldingen zoals `Download`; zet op `info` om imports te zien. De digest negeert de minimumlaag.
- `not_in_stash`-controle: hooguit 1x per uur, alleen events van de laatste 7 dagen, max. 50 items per run; zoekt per pad in Stash (`scene_filter.path EQUALS`) — **te verifiëren** op jouw Stash-versie.
- Bewaarregels: `dry_run: true` in `rules.yaml` weigert ook `--apply`/UI-uitvoeren; zet eerst `dry_run: false`.
- Het wekelijkse retentie-rapport slaat alleen tellingen op in `kv` (`retention_counts`), voert nooit uit.
- Login-rate-limit is per client-IP in geheugen. Achter Docker-bridge zie je mogelijk het bridge-IP; acceptabel voor LAN.

## 12. Uitbreidingsronde (na akkoord "voeg alles toe")

Toegevoegd, allemaal met tests:

| Gebied | Toevoeging |
|---|---|
| Betrouwbaarheid | Meldingswachtrij (outbox) met herhaalpogingen; stille uren; bundelen; tweede kanaal met eigen niveau; back-up/export + opruiming; webhook-replay (met ruwe payload); waarschuwing bij stille webhook |
| Inzicht | Tijd grab→import; grabs/imports per dag; schijf-voorspelling (lineaire trend) met waarschuwing; opslag per studio/tag/rating; duplicaten-QA; SABnzbd en Prowlarr; wekelijkse digest met kiesbare onderdelen |
| Bewaarregels | Voorwaarden studio, performer, o_counter, resolutie, codec, max. grootte; acties `tag` en `quarantine` (met definitieve stap); `only_when_free_below_gb`; rules.yaml-editor met validatie en .bak; ongedaan maken (unmonitor/tag/quarantine) |
| Beveiliging | Wachtwoord wijzigen; TOTP-2FA; auditlog; `/metrics` met token; `COOKIE_SECURE` |
| Gebruik | Licht/donker thema; PWA; filteren/sorteren in tabellen; "Nu uitvoeren"-knoppen; installatiecontrole (`/setup`) |

Bewust niet gebouwd (tegen de privacyregels of buiten scope): koppelingen met Plex/Tautulli/Seerr/Bazarr/Homepage/Discord-bot, aanvragen/ontdekken, speler, automatisch zoeken.

### Extra te verifiëren op Tower

- [ ] `PUT /movie/editor` met `tags` + `applyTags` (`add`/`remove`) en `POST /tag` in Whisparr v3 (voor `tag`/`quarantine`/ongedaan maken).
- [ ] Stash-velden `studio{name}`, `performers{name}`, `files{width height video_codec size}` (alleen nodig bij de extra voorwaarden en het opslagrapport).
- [ ] Prowlarr API v1: `/system/status`, `/health`, `/indexerstatus` (`disabledTill`).
- [ ] SABnzbd `api?mode=queue|version&output=json` (veldnamen `status`, `noofslots`, `paused`).
- [ ] Of `movie.studioTitle` in `GET /movie` zit (anders wordt de Stash-studio gebruikt).
- [ ] Of Whisparr's `diskspace` het pad van de rootfolder geeft (anders `DISK_PATH` instellen).

### Beperkingen

- Een geheime TOTP-sleutel staat in de database (achter login, niet versleuteld). Bij verlies: rij `totp_enabled` op `false` zetten of back-up terugzetten.
- De schijf-voorspelling is een lineaire trend en kan afwijken na grote opruimacties.
- Webhook-replay werkt alleen voor events met opgeslagen ruwe payload (`STORE_RAW_PAYLOADS=true`).
