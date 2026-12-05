"""Local SQLite outbox. Network I/O always happens outside a transaction."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
from uuid import uuid5
from zoneinfo import ZoneInfo


def utc_now():
    return datetime.now(timezone.utc)


def timestamp(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def pack(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


@contextmanager
def connection(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=15000")
    try:
        with db:
            yield db
    finally:
        db.close()


def enqueue(db, event_id, kind, at, payload):
    value = pack(payload)
    at = timestamp(at)
    result = db.execute("""INSERT INTO outbox_events (event_id, event_type, occurred_at, payload_json)
        VALUES (?, ?, ?, ?) ON CONFLICT(event_id) DO NOTHING""", (str(event_id), kind, at, value))
    if result.rowcount:
        return True
    previous = db.execute("""SELECT event_type, occurred_at, payload_json FROM outbox_events WHERE event_id = ?""",
                          (str(event_id),)).fetchone()
    if tuple(previous) != (kind, at, value):
        raise ValueError("An existing event has different content")
    return False


class Outbox:
    def __init__(self, settings):
        self.path = settings.analytics_db
        self.settings = settings
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS outbox_events (
                event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL, occurred_at TEXT NOT NULL,
                payload_json TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending'
                    CHECK (state IN ('pending','acked','quarantined')),
                attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL DEFAULT 0,
                ack_at TEXT, last_error TEXT)""")
            db.execute("""CREATE INDEX IF NOT EXISTS outbox_due
                ON outbox_events(state, next_attempt_at)""")
            db.execute("""CREATE TABLE IF NOT EXISTS edge_state (name TEXT PRIMARY KEY, value TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS pos_drafts (
                kind TEXT NOT NULL, reference TEXT NOT NULL, submitted_by TEXT NOT NULL, event_id TEXT NOT NULL,
                content TEXT NOT NULL, PRIMARY KEY(kind, reference))""")
            db.execute("""CREATE TABLE IF NOT EXISTS capture_seconds (at TEXT PRIMARY KEY, minute TEXT NOT NULL)""")
            db.execute("CREATE INDEX IF NOT EXISTS capture_by_minute ON capture_seconds (minute)")
            db.execute("""CREATE TABLE IF NOT EXISTS capture_minutes (
                minute TEXT PRIMARY KEY, expected_in INTEGER NOT NULL DEFAULT 0,
                expected_out INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0)""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(capture_minutes)")}
            if "second_mask" not in columns:
                db.execute("ALTER TABLE capture_minutes ADD COLUMN second_mask INTEGER NOT NULL DEFAULT 0")
                db.execute("ALTER TABLE capture_minutes ADD COLUMN revision INTEGER NOT NULL DEFAULT 0")
                db.execute("""UPDATE capture_minutes SET revision=closed, second_mask=coalesce((
                    SELECT sum(1 << CAST(strftime('%S', s.at) AS INTEGER)) FROM capture_seconds s
                    WHERE s.minute=capture_minutes.minute), 0)""")
            for name, value in (("device_id", settings.id), ("store_id", settings.store_id)):
                db.execute("INSERT OR IGNORE INTO edge_state VALUES (?, ?)", (name, str(value)))
                if db.execute("SELECT value FROM edge_state WHERE name = ?", (name,)).fetchone()[0] != str(value):
                    raise ValueError("The data directory already belongs to another device or store")

    def connection(self):
        return connection(self.path)

    def enqueue(self, event_id, kind, at, payload):
        with self.connection() as db:
            return enqueue(db, event_id, kind, at, payload)

    def due(self, when, limit=100):
        with self.connection() as db:
            rows = db.execute("""SELECT event_id, event_type, occurred_at, payload_json, attempts
                FROM outbox_events WHERE state = 'pending' AND next_attempt_at <= ?
                ORDER BY next_attempt_at, rowid LIMIT ?""", (when.timestamp(), min(limit, 100)))
            return [dict(row) for row in rows]

    def queue_stats(self, *, today_only=False):
        query = "SELECT state, count(*), min(occurred_at) FROM outbox_events"
        params = ()
        if today_only:
            zone = ZoneInfo(self.settings.timezone)
            day = utc_now().astimezone(zone).date()
            start = datetime.combine(day, time.min, zone)
            end = datetime.combine(day + timedelta(days=1), time.min, zone)
            query += " WHERE occurred_at >= ? AND occurred_at < ?"
            params = (timestamp(start), timestamp(end))
        with self.connection() as db:
            rows = db.execute(query + " GROUP BY state", params).fetchall()
        return ({row[0]: row[1] for row in rows}, next((row[2] for row in rows if row[0] == "pending"), None))

    def counts(self, *, today_only=False):
        return self.queue_stats(today_only=today_only)[0]

    def set_state(self, name, value):
        with self.connection() as db:
            set_state(db, name, value)

    def state(self):
        with self.connection() as db:
            return dict(db.execute("SELECT name, value FROM edge_state").fetchall())

    def queue_visit(self, check):
        ref = check["member_check_id"]
        return self.enqueue(uuid5(self.settings.id, "visit:" + ref), "member.visit_confirmed",
                            datetime.fromisoformat(check["verified_at"].replace("Z", "+00:00")),
                            {"member_check_id": ref})


def set_state(db, name, value):
    db.execute("""INSERT INTO edge_state VALUES (?, ?)
        ON CONFLICT(name) DO UPDATE SET value = excluded.value""", (name, value))
