"""SQLite storage with simple migrations."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

MIGRATIONS: list[str] = [
    """
    CREATE TABLE events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        received_at TEXT NOT NULL,
        event_type TEXT NOT NULL,
        movie_id INTEGER,
        download_id TEXT,
        has_stash_id INTEGER NOT NULL DEFAULT 0,
        is_upgrade INTEGER NOT NULL DEFAULT 0,
        raw_payload TEXT
    );
    CREATE INDEX idx_events_type ON events(event_type, received_at);
    CREATE TABLE snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        taken_at TEXT NOT NULL,
        data TEXT NOT NULL
    );
    CREATE TABLE alerts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT NOT NULL,
        type TEXT NOT NULL,
        level TEXT NOT NULL,
        subject_id TEXT NOT NULL DEFAULT '',
        message TEXT NOT NULL DEFAULT '',
        first_seen TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        last_notified TEXT,
        resolved_at TEXT,
        ignored INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX idx_alerts_key ON alerts(key, resolved_at);
    CREATE TABLE actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        executed_at TEXT NOT NULL,
        rule TEXT NOT NULL,
        movie_id INTEGER NOT NULL,
        action TEXT NOT NULL,
        title TEXT,
        result TEXT NOT NULL,
        http_status INTEGER
    );
    CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """,
    """
    ALTER TABLE actions ADD COLUMN undone INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE actions ADD COLUMN detail TEXT;
    CREATE TABLE outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        not_before TEXT NOT NULL,
        channel INTEGER NOT NULL DEFAULT 0,
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        level TEXT NOT NULL,
        event TEXT NOT NULL DEFAULT '',
        attempts INTEGER NOT NULL DEFAULT 0,
        bundleable INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE quarantine (
        movie_id INTEGER PRIMARY KEY,
        rule TEXT NOT NULL,
        since TEXT NOT NULL
    );
    CREATE TABLE audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        kind TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '',
        client TEXT NOT NULL DEFAULT ''
    );
    """,
]


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


class Database:
    def __init__(self, path: str) -> None:
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._migrate()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _migrate(self) -> None:
        with self._lock:
            self._conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER)")
            row = self._conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
            current = row["v"] or 0
            for i, script in enumerate(MIGRATIONS, start=1):
                if i > current:
                    self._conn.executescript(script)
                    self._conn.execute("INSERT INTO schema_version(version) VALUES (?)", (i,))
            self._conn.commit()

    def schema_version(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT MAX(version) AS v FROM schema_version").fetchone()
            return int(row["v"] or 0)

    def _exec(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return cur.lastrowid or 0

    def _all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ---- kv ----
    def kv_get(self, key: str, default: Any = None) -> Any:
        rows = self._all("SELECT value FROM kv WHERE key=?", (key,))
        return json.loads(rows[0]["value"]) if rows else default

    def kv_set(self, key: str, value: Any) -> None:
        self._exec(
            "INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)),
        )

    # ---- events ----
    def add_event(
        self,
        event_type: str,
        movie_id: int | None,
        download_id: str | None,
        has_stash_id: bool,
        is_upgrade: bool,
        raw_payload: str | None = None,
        received_at: datetime | None = None,
    ) -> int:
        return self._exec(
            "INSERT INTO events(received_at,event_type,movie_id,download_id,has_stash_id,"
            "is_upgrade,raw_payload) VALUES(?,?,?,?,?,?,?)",
            (
                iso(received_at or utcnow()),
                event_type,
                movie_id,
                download_id,
                int(has_stash_id),
                int(is_upgrade),
                raw_payload,
            ),
        )

    def list_events(self, event_type: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        if event_type:
            rows = self._all(
                "SELECT * FROM events WHERE event_type=? ORDER BY id DESC LIMIT ?",
                (event_type, limit),
            )
        else:
            rows = self._all("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def event_types(self) -> list[str]:
        return [r["event_type"] for r in self._all("SELECT DISTINCT event_type FROM events")]

    def count_events_since(self, event_type: str, since: datetime, upgrade: bool | None = None) -> int:
        sql = "SELECT COUNT(*) AS c FROM events WHERE event_type=? AND received_at>=?"
        params: list[Any] = [event_type, iso(since)]
        if upgrade is not None:
            sql += " AND is_upgrade=?"
            params.append(int(upgrade))
        return int(self._all(sql, tuple(params))[0]["c"])

    def stuck_grabs(self, older_than: datetime) -> list[dict[str, Any]]:
        """Grab events older than the threshold without a later matching Download event."""
        rows = self._all(
            """
            SELECT g.* FROM events g
            WHERE g.event_type='Grab' AND g.received_at<=?
              AND NOT EXISTS (
                SELECT 1 FROM events d WHERE d.event_type='Download'
                  AND d.received_at>=g.received_at
                  AND ((g.download_id IS NOT NULL AND d.download_id=g.download_id)
                       OR (g.movie_id IS NOT NULL AND d.movie_id=g.movie_id)))
            """,
            (iso(older_than),),
        )
        return [dict(r) for r in rows]

    def downloads_between(self, newer_than: datetime, older_than: datetime) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT * FROM events WHERE event_type='Download' AND movie_id IS NOT NULL "
            "AND received_at>=? AND received_at<=?",
            (iso(newer_than), iso(older_than)),
        )
        return [dict(r) for r in rows]

    # ---- snapshots ----
    def add_snapshot(self, data: dict[str, Any], taken_at: datetime | None = None) -> None:
        self._exec(
            "INSERT INTO snapshots(taken_at,data) VALUES(?,?)",
            (iso(taken_at or utcnow()), json.dumps(data)),
        )

    def latest_snapshot(self) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM snapshots ORDER BY id DESC LIMIT 1")
        if not rows:
            return None
        return {"taken_at": rows[0]["taken_at"], **json.loads(rows[0]["data"])}

    def snapshots_since(self, since: datetime) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM snapshots WHERE taken_at>=? ORDER BY id", (iso(since),))
        return [{"taken_at": r["taken_at"], **json.loads(r["data"])} for r in rows]

    def purge_snapshots(self, days: int) -> None:
        self._exec("DELETE FROM snapshots WHERE taken_at<?", (iso(utcnow() - timedelta(days=days)),))

    # ---- alerts ----
    def open_alert(self, key: str) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM alerts WHERE key=? AND resolved_at IS NULL", (key,))
        return dict(rows[0]) if rows else None

    def create_alert(self, key: str, type_: str, level: str, subject_id: str, message: str) -> int:
        now = iso(utcnow())
        return self._exec(
            "INSERT INTO alerts(key,type,level,subject_id,message,first_seen,last_seen) "
            "VALUES(?,?,?,?,?,?,?)",
            (key, type_, level, subject_id, message, now, now),
        )

    def touch_alert(self, alert_id: int, message: str, notified: bool = False) -> None:
        now = iso(utcnow())
        if notified:
            self._exec(
                "UPDATE alerts SET last_seen=?, message=?, last_notified=? WHERE id=?",
                (now, message, now, alert_id),
            )
        else:
            self._exec("UPDATE alerts SET last_seen=?, message=? WHERE id=?", (now, message, alert_id))

    def resolve_alert(self, alert_id: int) -> None:
        self._exec("UPDATE alerts SET resolved_at=? WHERE id=?", (iso(utcnow()), alert_id))

    def ignore_alert(self, alert_id: int) -> None:
        self._exec("UPDATE alerts SET ignored=1 WHERE id=?", (alert_id,))

    def open_alerts(self, type_: str | None = None) -> list[dict[str, Any]]:
        if type_:
            rows = self._all(
                "SELECT * FROM alerts WHERE resolved_at IS NULL AND type=? ORDER BY id DESC",
                (type_,),
            )
        else:
            rows = self._all("SELECT * FROM alerts WHERE resolved_at IS NULL ORDER BY id DESC")
        return [dict(r) for r in rows]

    def resolved_alerts(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self._all(
            "SELECT * FROM alerts WHERE resolved_at IS NOT NULL ORDER BY id DESC LIMIT ?", (limit,)
        )
        return [dict(r) for r in rows]

    # ---- actions ----
    def add_action(
        self,
        rule: str,
        movie_id: int,
        action: str,
        title: str | None,
        result: str,
        http_status: int | None,
        detail: str | None = None,
    ) -> int:
        return self._exec(
            "INSERT INTO actions(executed_at,rule,movie_id,action,title,result,http_status,detail) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (iso(utcnow()), rule, movie_id, action, title, result, http_status, detail),
        )

    def get_action(self, action_id: int) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM actions WHERE id=?", (action_id,))
        return dict(rows[0]) if rows else None

    def mark_undone(self, action_id: int) -> None:
        self._exec("UPDATE actions SET undone=1 WHERE id=?", (action_id,))

    def list_actions(self, limit: int = 200) -> list[dict[str, Any]]:
        return [dict(r) for r in self._all("SELECT * FROM actions ORDER BY id DESC LIMIT ?", (limit,))]

    # ---- events (extra queries) ----
    def events_since(self, since: datetime, types: tuple[str, ...]) -> list[dict[str, Any]]:
        marks = ",".join("?" for _ in types)
        rows = self._all(
            f"SELECT event_type,received_at,movie_id,download_id,is_upgrade FROM events "
            f"WHERE received_at>=? AND event_type IN ({marks}) ORDER BY received_at",
            (iso(since), *types),
        )
        return [dict(r) for r in rows]

    def last_event_time(self) -> datetime | None:
        rows = self._all("SELECT MAX(received_at) AS m FROM events")
        return parse_iso(rows[0]["m"]) if rows else None

    def count_events(self) -> int:
        return int(self._all("SELECT COUNT(*) AS c FROM events")[0]["c"])

    def get_event(self, event_id: int) -> dict[str, Any] | None:
        rows = self._all("SELECT * FROM events WHERE id=?", (event_id,))
        return dict(rows[0]) if rows else None

    def purge_old(self, event_days: int) -> dict[str, int]:
        cutoff = iso(utcnow() - timedelta(days=event_days))
        out: dict[str, int] = {}
        for name, sql in (
            ("events", "DELETE FROM events WHERE received_at<?"),
            ("alerts", "DELETE FROM alerts WHERE resolved_at IS NOT NULL AND resolved_at<?"),
            ("audit", "DELETE FROM audit WHERE at<?"),
        ):
            with self._lock:
                cur = self._conn.execute(sql, (cutoff,))
                self._conn.commit()
                out[name] = cur.rowcount
        return out

    # ---- outbox ----
    def outbox_add(
        self,
        channel: int,
        title: str,
        message: str,
        level: str,
        event: str,
        not_before: datetime,
        attempts: int = 0,
        bundleable: bool = False,
    ) -> int:
        return self._exec(
            "INSERT INTO outbox(created_at,not_before,channel,title,message,level,event,attempts,"
            "bundleable) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                iso(utcnow()),
                iso(not_before),
                channel,
                title,
                message,
                level,
                event,
                attempts,
                int(bundleable),
            ),
        )

    def outbox_due(self, now: datetime) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM outbox WHERE not_before<=? ORDER BY id", (iso(now),))
        return [dict(r) for r in rows]

    def outbox_count(self) -> int:
        return int(self._all("SELECT COUNT(*) AS c FROM outbox")[0]["c"])

    def outbox_delete(self, ids: list[int]) -> None:
        for i in ids:
            self._exec("DELETE FROM outbox WHERE id=?", (i,))

    def outbox_retry(self, row_id: int, attempts: int, not_before: datetime) -> None:
        self._exec(
            "UPDATE outbox SET attempts=?, not_before=? WHERE id=?",
            (attempts, iso(not_before), row_id),
        )

    # ---- quarantine ----
    def quarantine_set(self, movie_id: int, rule: str, since: datetime | None = None) -> None:
        self._exec(
            "INSERT INTO quarantine(movie_id,rule,since) VALUES(?,?,?) "
            "ON CONFLICT(movie_id) DO UPDATE SET rule=excluded.rule, since=excluded.since",
            (movie_id, rule, iso(since or utcnow())),
        )

    def quarantine_all(self) -> dict[int, tuple[str, datetime]]:
        out: dict[int, tuple[str, datetime]] = {}
        for r in self._all("SELECT * FROM quarantine"):
            since = parse_iso(r["since"])
            if since:
                out[int(r["movie_id"])] = (r["rule"], since)
        return out

    def quarantine_remove(self, movie_id: int) -> None:
        self._exec("DELETE FROM quarantine WHERE movie_id=?", (movie_id,))

    # ---- audit ----
    def audit_add(self, kind: str, detail: str = "", client: str = "") -> None:
        self._exec(
            "INSERT INTO audit(at,kind,detail,client) VALUES(?,?,?,?)",
            (iso(utcnow()), kind, detail, client),
        )

    def audit_list(self, limit: int = 300) -> list[dict[str, Any]]:
        return [dict(r) for r in self._all("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,))]

    # ---- backup ----
    def backup_to(self, dest: str) -> None:
        target = sqlite3.connect(dest)
        try:
            with self._lock:
                self._conn.backup(target)
        finally:
            target.close()
