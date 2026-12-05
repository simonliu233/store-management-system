"""Local SQLite storage. No remote connection or credentials are used."""
import os
import sqlite3
from contextlib import contextmanager
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from .config import ANALYTICS_DB, DATA_DIR


LOCAL_TIMEZONE = timezone(timedelta(hours=8))

def get_local_datetime():
    return datetime.now(LOCAL_TIMEZONE)

class DatabaseManager:
    def __init__(self, db_path=None, import_archives=True):
        self.path = Path(db_path or ANALYTICS_DB).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.record_interval = 180
        with self.connection() as conn:
            conn.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS recognition_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL, time TEXT NOT NULL, name TEXT NOT NULL,
                    emotion TEXT, confidence REAL, recorded_at REAL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS recognition_name_time
                    ON recognition_records(name, recorded_at);
                CREATE TABLE IF NOT EXISTS flow_records (
                    date TEXT PRIMARY KEY, left_to_right INTEGER NOT NULL DEFAULT 0,
                    right_to_left INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS flow_events (
                    event_id TEXT PRIMARY KEY, date TEXT NOT NULL,
                    time TEXT NOT NULL, direction TEXT NOT NULL,
                    track_id INTEGER NOT NULL, axis TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS metadata (key TEXT PRIMARY KEY, value TEXT);
            """)
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(recognition_records)")}
            if "person_id" not in columns:
                conn.execute("ALTER TABLE recognition_records ADD COLUMN person_id TEXT")
            if "owner_id" not in columns:
                conn.execute("ALTER TABLE recognition_records ADD COLUMN owner_id INTEGER")
            conn.execute("CREATE INDEX IF NOT EXISTS recognition_person_time ON recognition_records(owner_id, person_id, recorded_at)")
            conn.execute("CREATE INDEX IF NOT EXISTS recognition_owner_time ON recognition_records(owner_id, name, recorded_at)")
        if import_archives:
            self._import_archives()

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def local_now(self):
        return get_local_datetime()

    def _import_archives(self):
        """Copy the supplied archive once; never modify the original files."""
        with self.connection() as dest:
            if dest.execute("SELECT 1 FROM metadata WHERE key='archive_import_v1'").fetchone():
                return
            archive_dir = Path(os.getenv("FACE_APP_ARCHIVE_DIR", DATA_DIR / "archives")).resolve()
            archive_names = ("recognition_records.db", "flow_records.db")
            if not any((archive_dir / name).is_file() for name in archive_names):
                return
            dest.execute("BEGIN IMMEDIATE")
            if dest.execute("SELECT 1 FROM metadata WHERE key='archive_import_v1'").fetchone():
                return
            for name in archive_names:
                path = archive_dir / name
                if not path.is_file():
                    continue
                source = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
                try:
                    if name.startswith("recognition"):
                        rows = source.execute("SELECT date,time,name,emotion,confidence FROM recognition_records").fetchall()
                        dest.executemany("INSERT INTO recognition_records(date,time,name,emotion,confidence) VALUES(?,?,?,?,?)", rows)
                    else:
                        for date, forward, backward in source.execute("SELECT date,left_to_right,right_to_left FROM flow_records"):
                            dest.execute("""
                                INSERT INTO flow_records VALUES(?,?,?)
                                ON CONFLICT(date) DO UPDATE SET
                                left_to_right=MAX(left_to_right,excluded.left_to_right),
                                right_to_left=MAX(right_to_left,excluded.right_to_left)
                            """, (date, forward or 0, backward or 0))
                finally:
                    source.close()
            dest.execute("INSERT INTO metadata VALUES('archive_import_v1','done')")

    def add_record(self, name, emotion, confidence, *, owner_id=None, person_id=None):
        now = time.time()
        stamp = get_local_datetime()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute("""SELECT MAX(recorded_at) FROM recognition_records
                WHERE owner_id IS ? AND person_id IS ? AND (? IS NOT NULL OR name=?)""",
                (owner_id, person_id, person_id, name)).fetchone()[0]
            if last and now - last < self.record_interval:
                return False
            conn.execute(
                "INSERT INTO recognition_records(date,time,name,emotion,confidence,recorded_at,owner_id,person_id) VALUES(?,?,?,?,?,?,?,?)",
                (stamp.date().isoformat(), stamp.strftime("%H:%M:%S"), name, emotion, float(confidence), now, owner_id, person_id),
            )
        return True

    def get_records(self, limit=100, *, owner_id=None):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT date,time,name,emotion,confidence,person_id FROM recognition_records WHERE owner_id IS ? ORDER BY id DESC LIMIT ?",
                (owner_id, min(max(int(limit), 1), 1000),),
            )]

    def get_counts(self, date=None):
        date = date or self.local_now().date().isoformat()
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM flow_records WHERE date=?", (date,)).fetchone()
        return dict(row) if row else {"date": date, "left_to_right": 0, "right_to_left": 0}

    def record_crossings(self, events, axis="x", *, observed_at=None, live=False, revision=None):
        at = observed_at or datetime.now(timezone.utc)
        stamp = at.astimezone(LOCAL_TIMEZONE)
        date = stamp.date().isoformat()
        with self.connection() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for event in events:
                direction = event["direction"]
                if direction not in ("left_to_right", "right_to_left"):
                    raise ValueError("Invalid crossing direction")
                params = (event["event_id"], date, stamp.strftime("%H:%M:%S"), direction, int(event["track_id"]), axis)
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO flow_events (event_id,date,time,direction,track_id,axis) VALUES (?,?,?,?,?,?)",
                    params,
                )
                if not cursor.rowcount:
                    continue
                conn.execute(
                    """INSERT INTO flow_records VALUES(?,?,?)
                    ON CONFLICT(date) DO UPDATE SET
                    left_to_right=left_to_right+excluded.left_to_right,
                    right_to_left=right_to_left+excluded.right_to_left
                    """, (date, int(direction == "left_to_right"), int(direction == "right_to_left")))
        return self.get_counts(date)

    def reset_counts(self):
        date = self.local_now().date().isoformat()
        with self.connection() as conn:
            conn.execute("DELETE FROM flow_events WHERE date=?", (date,))
            conn.execute("INSERT INTO flow_records VALUES(?,0,0) ON CONFLICT(date) DO UPDATE SET left_to_right=0,right_to_left=0", (date,))
        return self.get_counts(date)

    def get_flow_records(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM flow_records ORDER BY date DESC LIMIT 365")]
