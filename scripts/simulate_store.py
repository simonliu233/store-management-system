"""Record repeatable synthetic store crossings through the real SQLite path."""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edge.src.traffic_storage import TrafficStorage  # noqa: E402
from edge.src.multistore.config import DeviceConfig  # noqa: E402
from edge.src.multistore.sync import Sync, device_lock  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("--at", help="ISO 8601 timestamp with offset")
    parser.add_argument("--forward", type=int, default=3)
    parser.add_argument("--backward", type=int, default=1)
    parser.add_argument("--offline", action="store_true")
    options = parser.parse_args()
    if not 0 <= options.forward <= 1000 or not 0 <= options.backward <= 1000:
        parser.error("Use between 0 and 1000 crossings per direction.")
    at = datetime.fromisoformat(options.at.replace("Z", "+00:00")) if options.at else datetime.now(timezone.utc)
    if at.tzinfo is None:
        parser.error("--at must include a UTC offset.")
    settings = DeviceConfig.read(options.config)
    if not settings.demo_frames:
        parser.error("Use an isolated demo device with demo_frames enabled.")
    session = uuid4().hex
    directions = ["left_to_right"] * options.forward + ["right_to_left"] * options.backward
    events = [{"event_id": f"{session}:{i}", "direction": direction, "track_id": i}
              for i, direction in enumerate(directions, start=1)]
    db = TrafficStorage(settings)
    db.record_crossings(events, observed_at=at)
    if not options.offline:
        with device_lock(settings.data_dir / "sync.lock"):
            Sync(db.outbox).run_once()
    print(json.dumps({"captured": len(events), "queue": db.outbox.counts()}))


if __name__ == "__main__":
    main()
