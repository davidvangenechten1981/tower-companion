# tower-companion ("Companion")

Private companion-app naast Whisparr v3 en Stash, bedoeld voor één Unraid-server op het LAN.

- **Webhook-ontvanger**: slaat Whisparr-events op en stuurt privémeldingen.
- **Statuspagina + dagelijkse digest**: wachtrij, ontbrekend, cutoff, schijfruimte, health, Stash, metadata-API.
- **Ketenwaakhond**: vastgelopen grabs, wachtrij-problemen, imports die niet in Stash staan, health, schijfruimte, uitval metadata-API.
- **Bewaarregels**: kandidaten om te unmonitoren/verwijderen op basis van Stash-kijkdata (standaard dry-run).
- **Match-QA**: verschillen tussen Whisparr en Stash, met CSV-export.

## Privacy

- Geen koppeling met Plex, Tautulli, Seerr, Bazarr, Homepage, Homarr, een Discord-bot of de familie-Discordserver.
- Meldingen bevatten standaard alleen tellingen en statussen (geen titels, performers, studio's of bestandsnamen). Titels alleen met `NOTIFY_INCLUDE_TITLES=true`.
- Gebruik voor meldingen alleen ntfy, Pushover of een webhook naar een **aparte privé-Discordserver**. Nooit de familieserver.
- Logs bevatten alleen id's, event-types, tellingen en foutcodes; een filter maskeert gevoelige velden en sleutels.
- De UI zit achter een login. Open zijn alleen `/healthz` en de webhook (met geheim).
- **Niet** in Nginx Proxy Manager zetten en **niet** op Homepage/Homarr. Toegang alleen via het LAN of later Tailscale.

## Installatie op Unraid

1. **Image publiceren (eenmalig).** Push de code naar een privé GitHub-repo en maak een tag: `git tag v0.1.0 && git push --tags`. GitHub Actions test en bouwt dan het image naar het **privé** pakket `ghcr.io/<jouw-github-naam>/tower-companion`.
2. **Inloggen bij GHCR op Tower.** Maak op GitHub een token (classic) met alleen `read:packages`. Op Tower (terminal):
   ```
   echo <TOKEN> | docker login ghcr.io -u <jouw-github-naam> --password-stdin
   ```
3. **Wachtwoord-hash maken** (op je pc of in de container):
   ```
   companion hash-password
   ```
   Kopieer de uitvoer (begint met `$2b$`). Bij gebruik in een `.env`-bestand: zet de hash tussen enkele aanhalingstekens. In de Unraid-template mag hij zonder.
4. **Geheimen genereren:** `python -c "import secrets;print(secrets.token_urlsafe(32))"` voor `SESSION_SECRET` en `WEBHOOK_SECRET`.
5. **Template importeren.** Kopieer `unraid/tower-companion.xml` naar `/boot/config/plugins/dockerMan/templates-user/` op Tower (pas eerst `JOUW-GITHUB-NAAM` aan). Docker → *Add Container* → kies `tower-companion`.
6. **Velden invullen:** `WHISPARR_URL`, `WHISPARR_API_KEY`, `STASH_URL`, `STASH_API_KEY`, `WEBHOOK_SECRET`, `UI_PASSWORD_HASH`, `SESSION_SECRET`, het meldingskanaal (`NOTIFY_*`) en de padmapping (`PATH_MAP_WHISPARR`, `PATH_MAP_STASH`). Er zijn geen mediamappen nodig. Appdata staat in `/mnt/user/appdata/tower-companion`.
7. **Starten en controleren:** open `http://192.168.0.213:8000/`, log in en gebruik *Instellingen → Verbindingen testen* en *Testmelding sturen*. In de container kun je ook `companion check` draaien.

Met ontbrekende verplichte instellingen start de container niet en toont de log een duidelijke Nederlandse foutmelding.

## Whisparr instellen

Whisparr → *Settings → Connect → + → Webhook*:

- URL: `http://192.168.0.213:8000/webhook/whisparr`
- Methode: `POST`
- Gebruikersnaam: willekeurig; **Wachtwoord = `WEBHOOK_SECRET`** (alternatief: URL `…/webhook/whisparr?token=<WEBHOOK_SECRET>`)
- Events: Grab, On Import/Download (incl. upgrades), Rename, Movie Added, Movie Delete, File Delete, Health Issue, Health Restored, Application Update, Manual Interaction Required.

Klik *Test*: er verschijnt een `Test`-event onder *Events*.

## Bewaarregels

Kopieer `rules.example.yaml` naar `/mnt/user/appdata/tower-companion/rules.yaml` en pas aan. Een ongeldig bestand schakelt alleen deze functie uit (met uitleg in de UI).

- `dry_run: true` (standaard): het rapport wordt getoond, er wordt nooit iets uitgevoerd.
- Uitvoeren kan pas met `dry_run: false` **en** een bevestiging (UI: vinkje + dialoog; CLI: `--apply --rule "naam"`).
- Items zonder koppeling met Stash worden overgeslagen; tags in `protect_tags` zijn beschermd.
- Maximaal `RETENTION_MAX_ACTIONS_PER_RUN` acties per uitvoering; alles wordt vastgelegd onder *Bewaarregels → Geschiedenis*.

## CLI

| Commando | Doet |
|---|---|
| `companion serve` | Start de app (standaard in de container) |
| `companion check` | Test verbindingen; toont versies en welke verwachte velden bestaan (alleen veldnamen) |
| `companion retention [--apply] [--rule NAAM] [--yes]` | Bewaarregels (standaard dry-run) |
| `companion qa [--csv pad]` | Match-QA |
| `companion digest [--send]` | Toon of stuur de digest |
| `companion hash-password` | Maakt een wachtwoord-hash |
| `companion test-notify` | Stuurt een testmelding |

Voorbeeld: `docker exec -it tower-companion companion check`.

## Contracttest

Sla de OpenAPI-spec van je Whisparr (`{WHISPARR_URL}/docs`) op als `openapi/whisparr-v3.json`. `pytest` controleert dan of alle gebruikte paden en methodes erin voorkomen (zonder bestand wordt de test overgeslagen). Draai dit na elke Whisparr-update.

## Ontwikkelen (Windows)

```
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
.venv\Scripts\python -m pytest -q
.venv\Scripts\ruff check . ; .venv\Scripts\ruff format --check . ; .venv\Scripts\mypy companion
docker compose up --build        # met een eigen .env, zie .env.example
```

Testdata is volledig synthetisch. Er worden tijdens de ontwikkeling geen calls naar Tower gedaan.
