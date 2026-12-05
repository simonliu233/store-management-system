"""Inventory a stopped SQLite database or a backup without accessing personal contents."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3


def inspect(path):
    path = Path(path).resolve(strict=True)
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.is_file() and sidecar.stat().st_size:
            raise ValueError("Inspect a frozen backup of this database to include its journal.")
    uri = path.as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        counts = {table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                  for table in ("user", "member", "recognition_records", "flow_records", "flow_events",
                                "outbox_events", "capture_minutes", "pos_drafts") if table in tables}
        if "flow_events" in tables:
            columns = {row[1] for row in db.execute("PRAGMA table_info(flow_events)")}
            counts["events_with_utc_time"] = (db.execute(
                "SELECT count(*) FROM flow_events WHERE occurred_at_utc IS NOT NULL"
            ).fetchone()[0] if "occurred_at_utc" in columns else 0)
        queue = (dict(db.execute("SELECT state, count(*) FROM outbox_events GROUP BY state"))
                 if "outbox_events" in tables else {})
        return {"mode": "dry_run", "integrity": db.execute("PRAGMA quick_check").fetchone()[0],
                "rows": counts, "queue": queue, "central_events_written": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database")
    options = parser.parse_args()
    try:
        print(json.dumps(inspect(options.database)))
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
