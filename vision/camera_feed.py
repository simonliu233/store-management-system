"""Capture the freshest store camera image independently of the detector."""

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from numpy import ndarray


LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class CameraFrame:
    sequence: int
    observed_at: datetime
    image: ndarray


class CameraUnavailable(RuntimeError):
    pass


class CameraFeed:
    def __init__(self, index, stream_id):
        self.stream_id = stream_id
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._last_request = time.monotonic()
        self._frame = None
        self._worker = threading.Thread(target=self._capture, args=(index,), daemon=True)
        self._worker.start()

    @property
    def running(self):
        return self._worker.is_alive()

    def latest(self):
        with self._lock:
            if self._stop.is_set():
                raise CameraUnavailable("門店攝影機已停止或無法讀取，請重新啟動。")
            self._last_request = time.monotonic()
            return self._frame

    def stop(self):
        self._stop.set()
        self._worker.join(timeout=1.0)

    def _capture(self, index):
        import cv2

        capture = None
        try:
            capture = cv2.VideoCapture(index)
            sequence = 0
            while not self._stop.is_set():
                started = time.monotonic()
                with self._lock:
                    idle = started - self._last_request
                if idle > 30:
                    break
                ok, image = capture.read()
                if not ok:
                    raise CameraUnavailable("The configured camera did not return an image.")
                at = datetime.now(timezone.utc)
                height, width = image.shape[:2]
                if width > 960:
                    image = cv2.resize(image, (960, max(1, round(height * 960 / width))))
                sequence += 1
                with self._lock:
                    self._frame = CameraFrame(sequence, at, image)
                self._stop.wait(max(0, 1 / 30 - (time.monotonic() - started)))
        except (CameraUnavailable, OSError, cv2.error):
            LOG.exception("Store camera capture failed")
        finally:
            self._stop.set()
            if capture is not None:
                capture.release()
            with self._lock:
                self._frame = None
