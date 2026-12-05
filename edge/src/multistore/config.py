"""An isolated configuration and directory for each registered edge device."""
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class DeviceConfig:
    id: UUID
    store_id: UUID
    store_name: str
    central_url: str
    key_file: Path
    data_dir: Path
    timezone: str
    currency: str
    forward_is_entry: bool
    counter_revision: int
    demo_frames: bool = False
    camera_index: int = 0

    @property
    def analytics_db(self):
        return self.data_dir / "analytics.db"

    def headers(self):
        key = self.key_file.read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{24,100}", key):
            raise ValueError("Invalid device credential file")
        return {"X-Device-ID": str(self.id), "X-Device-Key": key}

    def direction(self, physical):
        return "in" if (physical == "left_to_right") == self.forward_is_entry else "out"

    @classmethod
    def read(cls, path):
        path = Path(path).resolve()
        cfg = json.loads(path.read_text(encoding="utf-8"))
        central = urlsplit(cfg["central_url"])
        local = central.hostname in {"127.0.0.1", "::1", "localhost"}
        if (central.scheme not in {"https", "http"} or not central.hostname or central.username
                or central.password or central.query or central.fragment or central.path not in {"", "/"}
                or (central.scheme == "http" and not local)):
            raise ValueError("Central URL must use HTTPS or loopback HTTP")
        if type(cfg["forward_is_entry"]) is not bool or type(cfg["counter_revision"]) is not int:
            raise ValueError("Invalid counter calibration")
        if not 1 <= cfg["counter_revision"] <= 2_147_483_647:
            raise ValueError("Invalid counter revision")
        if not re.fullmatch(r"[A-Z]{3}", cfg["currency"]):
            raise ValueError("Invalid store currency")
        ZoneInfo(cfg["timezone"])
        demo = cfg.get("demo_frames", False)
        if type(demo) is not bool or (demo and not local):
            raise ValueError("Demo video input requires a loopback central service")
        camera = cfg.get("camera_index", 0)
        if type(camera) is not int or not 0 <= camera <= 15:
            raise ValueError("Invalid camera_index")
        return cls(UUID(cfg["device_id"]), UUID(cfg["store_id"]), cfg["store_name"],
                   cfg["central_url"].rstrip("/"), (path.parent / cfg["device_key_file"]).resolve(),
                   (path.parent / cfg["data_dir"]).resolve(), cfg["timezone"], cfg["currency"],
                   cfg["forward_is_entry"], cfg["counter_revision"], demo, camera)


def configured_device():
    path = os.getenv("OPS_DEVICE_CONFIG") or os.getenv("FACE_APP_DEVICE_CONFIG")
    if not path:
        raise ValueError("Set OPS_DEVICE_CONFIG or start the store with --config.")
    return DeviceConfig.read(path)
