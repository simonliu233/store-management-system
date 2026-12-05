"""Run vision and retain stream state while each application owns its storage and permissions."""
import json
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from .camera_feed import CameraFeed, CameraUnavailable
from .line_counter import LineCrossingCounter
from .tracking import load_person_tracker, track_people


class StreamBusy(ValueError):
    pass

class FrameWriteError(RuntimeError):
    pass


class FlowCounter:
    def __init__(self, database, model=None, settings_path=None):
        self.db = database
        self.model = model
        self.edge = getattr(database, "settings", None)
        self.pending_frame = None
        self.retry_timer = None
        self.last_observation = None
        self.capture = None
        self.lock = threading.RLock()
        self.counter = LineCrossingCounter()
        self.settings_path = Path(settings_path or database.path.parent / "flow-settings.json")
        cfg = {}
        if self.settings_path.is_file():
            cfg = json.loads(self.settings_path.read_text(encoding="utf-8"))
            self.counter.configure(cfg["axis"], cfg["line_position"], cfg["dead_band"],
                                   (cfg["roi_start"], cfg["roi_end"]))
        if self.edge:
            self.revision = max(self.edge.counter_revision, cfg.get("counter_revision", 1))
            if "forward_is_entry" in cfg and cfg["forward_is_entry"] != self.edge.forward_is_entry:
                self.revision += 1
            self._save_settings()
        self.session_counts = {"left_to_right": 0, "right_to_left": 0}
        self.stream_id = None
        self.last_frame = 0.0
        self.last_frame_index = -1
        self.last_size = None

    def _load_model(self):
        if self.model is None:
            self.model = load_person_tracker(self.settings_path.parent, connected=self.edge is not None)

    def reset_tracks(self):
        self.counter.clear()
        self.session_counts = {"left_to_right": 0, "right_to_left": 0}
        if self.model is not None and getattr(self.model, "predictor", None):
            for tracker in getattr(self.model.predictor, "trackers", []):
                tracker.reset()
        self.last_frame_index = -1
        self.last_size = None
        self.last_observation = None

    def release_stream(self, stream_id):
        with self.lock:
            if stream_id == self.stream_id:
                self.stream_id = None
                if self.capture is not None:
                    self.capture.stop()
                    if not self.capture.running:
                        self.capture = None
                self.reset_tracks()
                if self.edge and not self.pending_frame:
                    self.db.outbox.set_state("camera_state", "paused")

    def stats(self):
        return {**self.db.get_counts(), **self.counter.settings(),
                "session_left_to_right": self.session_counts["left_to_right"],
                "session_right_to_left": self.session_counts["right_to_left"],
                "forward_label": "左 → 右" if self.counter.axis == "x" else "上 → 下",
                "backward_label": "右 → 左" if self.counter.axis == "x" else "下 → 上",
                "timestamp": self.db.local_now().isoformat()}

    def _save_settings(self):
        values = self.counter.settings()
        if self.edge:
            values.update(counter_revision=self.revision, forward_is_entry=self.edge.forward_is_entry)
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.settings_path.with_suffix(".tmp")
        temp.write_text(json.dumps(values), encoding="utf-8")
        temp.replace(self.settings_path)

    def configure(self, cfg):
        with self.lock:
            self.flush_pending()
            previous = self.counter.settings()
            self.counter.configure(
                cfg.get("axis", self.counter.axis),
                cfg.get("line_position", self.counter.position),
                cfg.get("dead_band", self.counter.band),
                (cfg.get("roi_start", self.counter.roi[0]), cfg.get("roi_end", self.counter.roi[1])),
            )
            self.reset_tracks()
            if self.edge and previous != self.counter.settings():
                self.revision += 1
            self._save_settings()
            return self.stats()

    def _retry_write(self):
        with self.lock:
            self.retry_timer = None
            try:
                self.flush_pending()
            except FrameWriteError:
                pass  # flush_pending schedules the next attempt.

    def flush_pending(self):
        if self.pending_frame is None:
            return
        owner, events, axis, at, live, revision = self.pending_frame
        try:
            self.db.record_crossings(events, axis, observed_at=at, live=live, revision=revision)
        except sqlite3.Error as exc:
            if self.retry_timer is None:
                self.retry_timer = threading.Timer(2, self._retry_write)
                self.retry_timer.daemon = True
                self.retry_timer.start()
            if self.edge:
                try:
                    self.db.outbox.set_state("camera_state", "error")
                except sqlite3.Error:
                    pass
            raise FrameWriteError from exc
        self.pending_frame = None
        if owner == self.stream_id:
            for event in events:
                self.session_counts[event["direction"]] += 1

    def start_camera(self, stream_id):
        with self.lock:
            if self.capture is not None and self.capture.running:
                raise StreamBusy("另一個分頁正在計數，請先在該分頁按「停止」。")
            self.flush_pending()
            self.reset_tracks()
            self.capture = CameraFeed(self.edge.camera_index, stream_id)
            self.stream_id = stream_id
            self.last_frame = 0.0
            self.last_camera_sequence = 0

    def latest_camera_frame(self, stream_id):
        capture = self.capture
        if capture is None or capture.stream_id != stream_id:
            raise CameraUnavailable("請先啟動門店攝影機。")
        return capture.latest()

    def process_camera(self, stream_id, frame_index):
        with self.lock:
            self.flush_pending()
            frame = self.latest_camera_frame(stream_id)
            if frame is None or frame.sequence == self.last_camera_sequence:
                return {"waiting_for_frame": True}
            self.last_camera_sequence = frame.sequence
            return self.process_frame(frame.image.copy(), stream_id, frame_index, live=True,
                                      observed_at=frame.observed_at)

    def process_frame(self, frame, stream_id="local", frame_index=None, *, live=False, observed_at=None, media_time=None):
        with self.lock:
            self.flush_pending()
            now = time.monotonic()
            if self.stream_id and stream_id != self.stream_id and now - self.last_frame < 20:
                raise StreamBusy("另一個分頁正在計數，請先在該分頁按「停止」。")
            changed = stream_id != self.stream_id
            if not changed and frame_index is not None and frame_index == self.last_frame_index and self.last_observation is not None:
                return {**self.stats(), **self.last_observation}
            if changed or (live and now - self.last_frame > 4.0) or frame.shape[:2] != self.last_size:
                totals = self.session_counts
                self.reset_tracks()
                if not changed:
                    self.session_counts = totals
                self.stream_id = stream_id
            if frame_index is not None and frame_index <= self.last_frame_index:
                raise ValueError("影格順序錯誤，請停止後重新開始。")
            self.last_observation = None
            self.last_frame = now
            self.last_size = frame.shape[:2]
            if frame_index is not None:
                self.last_frame_index = frame_index
            self._load_model()
            device_key = "OPS_TORCH_DEVICE" if self.edge else "FACE_APP_DEVICE"
            observations, boxes = track_people(self.model, frame, os.environ.get(device_key, "cpu"))
            # Use the source timestamp so slower decoding does not age out a replay track.
            track_time = media_time if media_time is not None and not live else now
            events = self.counter.update(observations, track_time)
            at = observed_at or datetime.now(timezone.utc)
            if self.edge:
                for event in events:
                    event.update(occurred_at=at.astimezone(timezone.utc).isoformat(timespec='microseconds'), counter_revision=self.revision,
                                 store_direction=self.edge.direction(event["direction"]))
            self.last_frame = time.monotonic()
            self.last_observation = {"boxes": boxes, "events": events, "active_tracks": len(observations),
                                     "processing_time": round(self.last_frame - now, 3)}
            if self.edge or events:
                self.pending_frame = (stream_id, events, self.counter.axis, at, live, getattr(self, "revision", None))
                self.flush_pending()
            return {**self.stats(), **self.last_observation}
