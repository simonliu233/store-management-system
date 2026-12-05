"""Save store crossings and their upload events in one SQLite transaction."""
from uuid import uuid5
from zoneinfo import ZoneInfo

from .multistore.coverage import record_frame
from .multistore.outbox import Outbox, enqueue, timestamp, utc_now


class TrafficStorage:
    def __init__(self, settings):
        self.settings = settings
        self.outbox = Outbox(settings)
        self.path = self.outbox.path
        self.zone = ZoneInfo(settings.timezone)
        with self.outbox.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS flow_records (
                    date TEXT PRIMARY KEY, left_to_right INTEGER NOT NULL DEFAULT 0,
                    right_to_left INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS flow_events (
                    event_id TEXT PRIMARY KEY, date TEXT NOT NULL, time TEXT NOT NULL,
                    direction TEXT NOT NULL, track_id INTEGER NOT NULL, axis TEXT NOT NULL,
                    occurred_at_utc TEXT NOT NULL, counter_revision INTEGER NOT NULL, store_direction TEXT NOT NULL
                );
            """)
        with self.outbox.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(flow_events)")}
            for column, kind in (("occurred_at_utc", "TEXT"), ("counter_revision", "INTEGER"), ("store_direction", "TEXT")):
                if column not in columns:
                    db.execute(f"ALTER TABLE flow_events ADD COLUMN {column} {kind}")

    def get_flow_records(self):
        with self.outbox.connection() as db:
            return [dict(row) for row in db.execute("SELECT * FROM flow_records ORDER BY date DESC LIMIT 365")]

    def local_now(self):
        return utc_now().astimezone(self.zone)

    def get_counts(self, date=None):
        date = date or self.local_now().date().isoformat()
        with self.outbox.connection() as db:
            row = db.execute("SELECT * FROM flow_records WHERE date = ?", (date,)).fetchone()
        return dict(row) if row else {"date": date, "left_to_right": 0, "right_to_left": 0}

    def record_crossings(self, events, axis="x", *, observed_at=None, live=False, revision=None):
        instant = observed_at or utc_now()
        stamp = instant.astimezone(self.zone)
        day = stamp.date().isoformat()
        revision = self.settings.counter_revision if revision is None else revision
        directions = []
        with self.outbox.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            for event in events:
                physical = event["direction"]
                if physical not in {"left_to_right", "right_to_left"}:
                    raise ValueError("Invalid crossing direction")
                direction = self.settings.direction(physical)
                saved = db.execute("""INSERT INTO flow_events
                    (event_id, date, time, direction, track_id, axis, occurred_at_utc, counter_revision, store_direction)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(event_id) DO NOTHING""",
                    (event["event_id"], day, stamp.strftime("%H:%M:%S"), physical, int(event["track_id"]), axis,
                     timestamp(instant), revision, direction))
                if not saved.rowcount:
                    continue
                db.execute("""INSERT INTO flow_records VALUES (?, ?, ?)
                    ON CONFLICT(date) DO UPDATE SET
                    left_to_right = left_to_right + excluded.left_to_right,
                    right_to_left = right_to_left + excluded.right_to_left""",
                    (day, int(physical == "left_to_right"), int(physical == "right_to_left")))
                enqueue(db, uuid5(self.settings.id, event["event_id"]), "footfall.crossed", instant,
                        {"direction": direction, "counter_revision": revision})
                directions.append(direction)
            record_frame(db, instant, directions, live)
        return self.get_counts(day)
