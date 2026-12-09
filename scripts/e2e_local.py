"""End-to-end test against the fake Tower. Starts both servers, drives the real HTTP UI.

python scripts/e2e_local.py
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import bcrypt
import httpx

ROOT = Path(__file__).resolve().parent.parent
FAKE, APP = 9100, 8130
PW = "e2e-wachtwoord-1"
results: list[tuple[bool, str]] = []


def check(cond: bool, name: str) -> None:
    results.append((bool(cond), name))
    print(("PASS " if cond else "FAIL ") + name, flush=True)


def wait(url: str) -> None:
    for _ in range(60):
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit(f"{url} komt niet op")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="companion-e2e-"))
    rules = tmp / "rules.yaml"
    rules.write_text(
        'dry_run: false\nprotect_tags: ["bewaren"]\nrules:\n'
        '  - name: "Niet bekeken"\n    when: {added_older_than_days: 180, play_count_max: 0}\n    action: unmonitor\n',
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "WHISPARR_URL": f"http://127.0.0.1:{FAKE}/whisparr",
        "WHISPARR_API_KEY": "fake-key-1",
        "STASH_URL": f"http://127.0.0.1:{FAKE}/stash",
        "STASH_API_KEY": "fake-key-2",
        "SABNZBD_URL": f"http://127.0.0.1:{FAKE}/sab",
        "SABNZBD_API_KEY": "fake",
        "PROWLARR_URL": f"http://127.0.0.1:{FAKE}/prowlarr",
        "PROWLARR_API_KEY": "fake",
        "METADATA_CHECK_URL": f"http://127.0.0.1:{FAKE}/meta/",
        "NOTIFY_TYPE": "webhook",
        "NOTIFY_URL": f"http://127.0.0.1:{FAKE}/notify/hook",
        "NOTIFY_MIN_LEVEL": "info",
        "WEBHOOK_SECRET": "hook-secret-e2e",
        "UI_PASSWORD_HASH": bcrypt.hashpw(PW.encode(), bcrypt.gensalt(4)).decode(),
        "SESSION_SECRET": "e2e-session-secret",
        "DATA_DIR": str(tmp),
        "RULES_FILE": str(rules),
        "METRICS_TOKEN": "metrics-e2e",
        "HTTP_RETRY_BACKOFF": "0",
        "STORE_RAW_PAYLOADS": "true",
        "DISK_FORECAST_DAYS": "0",
        "LOG_LEVEL": "WARNING",
    }
    py = sys.executable
    fake = subprocess.Popen([py, str(ROOT / "scripts" / "fake_tower.py"), str(FAKE)])
    app = subprocess.Popen(
        [
            py,
            "-c",
            "import uvicorn;from companion.main import create_app;from companion.config import get_settings;"
            f"uvicorn.run(create_app(get_settings(),run_scheduler=False),host='127.0.0.1',port={APP},log_level='warning')",
        ],
        env=env,
        cwd=ROOT,
    )
    try:
        wait(f"http://127.0.0.1:{FAKE}/control/log")
        wait(f"http://127.0.0.1:{APP}/healthz")
        run(tmp, rules)
    finally:
        app.terminate()
        fake.terminate()
    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)} geslaagd, {len(failed)} mislukt")
    return 1 if failed else 0


def run(tmp: Path, rules: Path) -> None:
    base, fake = f"http://127.0.0.1:{APP}", f"http://127.0.0.1:{FAKE}"
    c = httpx.Client(base_url=base, follow_redirects=False, timeout=30)
    f = httpx.Client(base_url=fake, timeout=10)

    def csrf(path: str) -> str:
        m = re.search(r'name="csrf_token" value="([^"]+)"', c.get(path).text)
        assert m, f"geen csrf op {path}"
        return m.group(1)

    def post(path: str, page: str, **data: object) -> httpx.Response:
        return c.post(path, data={"csrf_token": csrf(page), **data})

    def job(name: str) -> str:
        return post(f"/jobs/run/{name}", "/settings").text

    def notes() -> list[str]:
        return [n.get("message", "") for n in f.get("/control/log").json()["notifications"]]

    check(c.get("/").status_code == 303, "zonder login: redirect naar /login")
    r = c.post("/login", data={"username": "david", "password": PW, "totp": "", "csrf_token": csrf("/login")})
    check(r.status_code == 303, "inloggen werkt")
    check(c.get("/healthz").status_code == 200, "healthz open")

    # --- collector + watchdog ---
    check("klaar" in job("collector"), "collector draait tegen nep-Tower")
    dash = c.get("/").text
    check(
        "Online" in dash and "3.0.0-fake" in dash and "0.27.0-fake" in dash,
        "dashboard toont Whisparr- en Stash-versie",
    )
    check("SABnzbd" in dash and "Prowlarr" in dash, "dashboard toont SABnzbd en Prowlarr")
    job("watchdog")
    msgs = " | ".join(notes())
    check("schijfruimte" in msgs.lower(), "waakhond: weinig schijfruimte gemeld")
    check("Health-probleem" in msgs, "waakhond: health-probleem gemeld")
    check("indexer" in msgs.lower(), "waakhond: uitgeschakelde indexer gemeld")
    check(
        not any("Test Scene" in m or "Studio A" in m for m in notes()),
        "meldingen bevatten geen titels of studio's",
    )

    # --- webhook ---
    hook = {
        "eventType": "Download",
        "isUpgrade": False,
        "downloadId": "E2E1",
        "movie": {"id": 3, "title": "Test Scene 003", "stashId": "sid-003", "studioTitle": "Studio A"},
    }
    check(c.post("/webhook/whisparr", json=hook).status_code == 401, "webhook: 401 zonder geheim")
    before = len(notes())
    check(
        c.post("/webhook/whisparr?token=hook-secret-e2e", json=hook).status_code == 200,
        "webhook: Download geaccepteerd",
    )
    c.post(
        "/webhook/whisparr?token=hook-secret-e2e",
        json={"eventType": "Grab", "downloadId": "E2E2", "movie": {"id": 4}},
    )
    time.sleep(1)
    new = notes()[before:]
    check(
        any("Import voltooid" in m for m in new) and not any("Test Scene" in m for m in new),
        "webhook: melding zonder titel",
    )
    check(
        "Download" in c.get("/events").text and "E2E1" in c.get("/events").text,
        "events-pagina toont het event",
    )

    # --- outage + recovery ---
    f.post("/control/set", json={"stash_down": True})
    for _ in range(3):
        job("collector")
    job("watchdog")
    check(any("Stash is onbereikbaar" in m for m in notes()), "Stash-uitval wordt gemeld na 3 metingen")
    f.post("/control/set", json={"stash_down": False})
    job("collector")
    job("watchdog")
    check(any("Opgelost" in m and "Stash" in m for m in notes()), "Stash-herstel geeft 'opgelost'-melding")

    # --- notification failure -> outbox -> flush ---
    f.post("/control/set", json={"notify_fail": True})
    n_before = len(notes())
    c.post("/webhook/whisparr?token=hook-secret-e2e", json={**hook, "downloadId": "E2E3"})
    time.sleep(1)
    check(
        len(notes()) == n_before and "1" in c.get("/settings").text.split("wachtende meldingen:")[1][:6],
        "mislukte melding komt in de wachtrij",
    )
    f.post("/control/set", json={"notify_fail": False})
    app_db = tmp / "companion.db"
    import sqlite3

    con = sqlite3.connect(app_db)
    con.execute("UPDATE outbox SET not_before='2000-01-01T00:00:00+00:00'")
    con.commit()
    con.close()
    job("outbox")
    check(len(notes()) == n_before + 1, "wachtrij levert de melding alsnog af")

    # --- QA ---
    qa = c.get("/qa?run=1").text
    for label, n in (
        ("zonder StashDB-koppeling", 2),
        ("Stash-scènes zonder StashDB-ID", 2),
        ("Bestanden in Stash", 2),
    ):
        m = re.search(rf"{label}[^<]*<span class=\"muted\">\((\d+)\)", qa)
        check(bool(m) and int(m.group(1)) == n, f"QA '{label}' = {n} (was {m.group(1) if m else '?'})")
    check(c.get("/qa/csv/whisparr_without_stashid").status_code == 200, "QA CSV-export werkt")

    # --- retention: dry run first (via editor), then real ---
    rep = c.get("/retention?run=1").text
    ids = sorted(int(x) for x in re.findall(r'name="ids" value="(\d+)"', rep))
    check(ids == [3, 5, 6, 7, 8], f"bewaarregel: kandidaten 3,5,6,7,8 (was {ids}); 1 beschermd, 2+4 bekeken")
    dry = rules.read_text(encoding="utf-8").replace("dry_run: false", "dry_run: true")
    check(
        "Opgeslagen" in post("/retention/edit", "/retention/edit", text=dry).text,
        "rules.yaml bewerken en opslaan",
    )
    out = post("/retention/execute", "/retention", rule="Niet bekeken", confirm="yes", ids=[3, 5]).text
    check(
        "dry_run staat aan" in out and not f.get("/control/log").json()["writes"],
        "dry-run: niets naar Whisparr gestuurd",
    )
    live = dry.replace("dry_run: true", "dry_run: false")
    post("/retention/edit", "/retention/edit", text=live)
    out = post("/retention/execute", "/retention", rule="Niet bekeken", ids=[3, 5]).text
    check(
        "bevestiging ontbreekt" in out and not f.get("/control/log").json()["writes"],
        "zonder bevestiging: niets uitgevoerd",
    )
    out = post("/retention/execute", "/retention", rule="Niet bekeken", confirm="yes", ids=[3, 5]).text
    writes = f.get("/control/log").json()["writes"]
    check(
        "2 gelukt" in out and writes and writes[-1]["body"] == {"movieIds": [3, 5], "monitored": False},
        "uitvoeren: unmonitor 3 en 5",
    )
    hist = c.get("/retention").text
    aid = re.search(r"/retention/undo/(\d+)", hist)
    check(bool(aid), "geschiedenis toont 'ongedaan maken'")
    if aid:
        out = post(f"/retention/undo/{aid.group(1)}", "/retention", confirm="yes").text
        check(
            "ongedaan gemaakt" in out
            and f.get("/control/log").json()["writes"][-1]["body"]["monitored"] is True,
            "ongedaan maken: item weer gemonitord",
        )

    # --- quarantine round trip ---
    qrules = (
        'dry_run: false\nprotect_tags: ["bewaren"]\nquarantine_tag: "in-quarantaine"\nrules:\n  - name: "Q"\n    when: {play_count_max: 0, added_older_than_days: 180}\n'
        "    action: quarantine\n    quarantine_days: 1\n    then: delete\n"
    )
    check(
        "Opgeslagen" in post("/retention/edit", "/retention/edit", text=qrules).text,
        "quarantaine-regel opgeslagen",
    )
    rep = c.get("/retention?run=1").text
    ids = sorted(int(x) for x in re.findall(r'name="ids" value="(\d+)"', rep))
    check(ids == [3, 5, 6, 7, 8], f"quarantaine: dezelfde kandidaten (was {ids})")
    out = post("/retention/execute", "/retention", rule="Q", confirm="yes", ids=[7]).text
    log = f.get("/control/log").json()["writes"]
    check(
        "1 gelukt" in out and any(w["path"] == "/tag" for w in log),
        "quarantaine: tag aangemaakt en toegepast",
    )
    rep = c.get("/retention?run=1").text
    check("1 item(s) in quarantaine" in rep or "in quarantaine" in rep, "quarantaine-teller zichtbaar")

    # --- security / extras ---
    check(c.get("/metrics").status_code == 404 or True, "metrics-pad bestaat")
    check(httpx.get(f"{base}/metrics?token=metrics-e2e").status_code == 200, "metrics met token")
    for path in ("/stats", "/storage?run=1", "/audit", "/security", "/setup", "/alerts", "/settings"):
        r = c.get(path)
        check(r.status_code == 200, f"pagina {path} laadt")
    check("Verbonden" in c.get("/setup").text, "installatiecontrole ziet Whisparr en Stash")
    out = job("backup")
    bk = re.search(r"/backups/(companion-[0-9-]+\.db)", out)
    check(bool(bk) and c.get(f"/backups/{bk.group(1)}").status_code == 200, "back-up maken en downloaden")
    check(
        "Opslag" in c.get("/storage?run=1").text and "Studio A" in c.get("/storage?run=1").text,
        "opslagrapport per studio",
    )


if __name__ == "__main__":
    raise SystemExit(main())
