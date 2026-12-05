"""Record distinct seconds with processed live frames, then seal UTC minutes."""
import json
from datetime import datetime, timedelta
from uuid import uuid5

from .outbox import enqueue, set_state, timestamp


def record_frame(db, at, directions, live):
    bit = (1 << at.second) if live else 0
    minute = timestamp(at.replace(second=0, microsecond=0))
    db.execute("""INSERT INTO capture_minutes (minute, second_mask, expected_in, expected_out)
        VALUES (?, ?, ?, ?) ON CONFLICT(minute) DO UPDATE SET
            second_mask = second_mask | excluded.second_mask,
            expected_in = expected_in + excluded.expected_in,
            expected_out = expected_out + excluded.expected_out, closed = 0
        WHERE (second_mask | excluded.second_mask) <> second_mask
           OR excluded.expected_in > 0 OR excluded.expected_out > 0""",
        (minute, bit, directions.count("in"), directions.count("out")))
    set_state(db, "camera_state", "running")
    set_state(db, "last_processed_at", timestamp(at))


def close_minutes(outbox, at):
    cutoff = timestamp((at - timedelta(seconds=3)).replace(second=0, microsecond=0))
    with outbox.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute("""SELECT m.minute, m.expected_in, m.expected_out, m.second_mask, m.revision
            FROM capture_minutes m WHERE closed = 0 AND minute < ? ORDER BY minute LIMIT 720""", (cutoff,)).fetchall()
        for row in rows:
            start = datetime.fromisoformat(row["minute"])
            event_id = uuid5(outbox.settings.id, "coverage:" + row["minute"])
            revision = row["revision"] + 1
            seconds = row["second_mask"].bit_count()
            payload = {"minute_start_utc": row["minute"], "processed_seconds": seconds,
                       "expected_in": row["expected_in"], "expected_out": row["expected_out"]}
            if revision > 1:
                # Pre-upgrade seals discarded their per-second evidence. Keep their proven lower bound.
                original = db.execute("SELECT payload_json FROM outbox_events WHERE event_id=?", (str(event_id),)).fetchone()
                if original:
                    payload["processed_seconds"] = max(seconds, json.loads(original[0])["processed_seconds"])
                payload["revision"] = revision
                event_id = uuid5(event_id, str(revision))
            enqueue(db, event_id, "footfall.coverage_minute", start + timedelta(minutes=1), payload)
            db.execute("UPDATE capture_minutes SET closed = 1, revision = ? WHERE minute = ?", (revision, row["minute"]))
