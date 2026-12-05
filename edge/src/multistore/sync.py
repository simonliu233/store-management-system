"""One sync process per device. Batch receipts are handled independently."""
import json
import os
import random
import re
from contextlib import contextmanager
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

from .central import CentralClient, CentralError
from .coverage import close_minutes
from .outbox import timestamp, utc_now

FINAL_STATUS = {"accepted": "acked", "duplicate": "acked", "rejected": "quarantined"}
REASON = re.compile(r"[a-z0-9_]{1,60}\Z")


@contextmanager
def device_lock(path):
    with Path(path).open("a+b") as file:
        if not file.tell():
            file.write(b"\0")
            file.flush()
        file.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def retry_delay(header, now):
    if not header:
        return None
    try:
        seconds = int(header) if header.isdigit() else (parsedate_to_datetime(header) - now).total_seconds()
        return max(1, min(3600, seconds))
    except (TypeError, ValueError, OverflowError):
        return None


class Sync:
    def __init__(self, outbox, client=None):
        self.outbox = outbox
        self.client = client or CentralClient(outbox.settings)
        self.next_heartbeat = 0
        self.auth_pause_until = 0

    def apply_receipts(self, rows, receipts, now, *, wait=None, fallback="missing_receipt"):
        with self.outbox.connection() as db:
            for row in rows:
                item = receipts.get(row["event_id"], {})
                state = FINAL_STATUS.get(item.get("status"), "pending")
                reason = item.get("reason_code", fallback)
                if not isinstance(reason, str) or not REASON.fullmatch(reason):
                    reason = "invalid_receipt"
                delay = wait if wait is not None else min(300, 2 ** min(8, row["attempts"] + 1)) + random.random()
                db.execute("""UPDATE outbox_events SET state = ?, attempts = attempts + 1,
                    ack_at = ?, last_error = ?, next_attempt_at = ?
                    WHERE event_id = ? AND state = 'pending'""",
                    (state, timestamp(now) if state == "acked" else None, reason if state != "acked" else None,
                     now.timestamp() + delay, row["event_id"]))

    def push(self, now):
        rows = self.outbox.due(now)
        if not rows:
            return
        events = [{"event_id": row["event_id"], "type": row["event_type"],
                   "occurred_at": row["occurred_at"], "payload": json.loads(row["payload_json"])} for row in rows]
        try:
            result = self.client.call("POST", "/api/v1/events/batch", {"schema_version": 1, "events": events})
        except CentralError as exc:
            if exc.status in (401, 403):
                self.auth_pause_until = now.timestamp() + 30
                self.outbox.set_state("sync_state", "auth_paused")
                return
            delay = retry_delay(exc.retry_after, now) if exc.status == 429 else None
            self.apply_receipts(rows, {}, now, wait=delay, fallback="http_retry")
            self.outbox.set_state("sync_state", "waiting")
            return
        values = result.get("results")
        receipts = {}
        if isinstance(values, list):
            for item in values:
                event_id = item.get("event_id") if isinstance(item, dict) else None
                if isinstance(event_id, str) and item.get("status") in ("accepted", "duplicate", "retry", "rejected"):
                    receipts[event_id] = item if event_id not in receipts else {}
        self.apply_receipts(rows, receipts, now)
        self.outbox.set_state("sync_state", "online")

    def heartbeat(self, now):
        state = self.outbox.state()
        last = state.get("last_processed_at")
        camera = state.get("camera_state", "paused")
        if camera == "running" and (not last or (now - datetime.fromisoformat(last)).total_seconds() > 15):
            camera = "paused"
        body = {"camera_state": camera, "last_processed_at": last, "sent_at": timestamp(now),
                "outbox_depth": self.outbox.counts().get("pending", 0), "version": "1.0"}
        try:
            response = self.client.call("POST", "/api/v1/devices/heartbeat", body)
        except CentralError as exc:
            if exc.status in (401, 403):
                self.auth_pause_until = now.timestamp() + 30
                self.outbox.set_state("sync_state", "auth_paused")
            else:
                self.outbox.set_state("sync_state", "waiting")
            return
        self.outbox.set_state("sync_state", "online")
        self.outbox.set_state("last_heartbeat_at", timestamp(now))
        skew = response.get("clock_skew_seconds")
        if isinstance(skew, int):
            self.outbox.set_state("clock_skew_seconds", str(skew))

    def run_once(self, now=None):
        now = now or utc_now()
        close_minutes(self.outbox, now)
        if now.timestamp() < self.auth_pause_until:
            return
        self.push(now)
        if now.timestamp() >= self.next_heartbeat and now.timestamp() >= self.auth_pause_until:
            self.heartbeat(now)
            self.next_heartbeat = now.timestamp() + 30
