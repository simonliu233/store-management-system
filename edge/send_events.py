"""Start the independent door-counter/POS queue worker."""
import argparse
import logging
import sqlite3
import time

from pathlib import Path
import sys

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from edge.src.multistore.config import DeviceConfig
from edge.src.multistore.outbox import Outbox
from edge.src.multistore.sync import Sync, device_lock


def main():
    parser = argparse.ArgumentParser(description="FaceTech device synchronization")
    parser.add_argument("--config", required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = DeviceConfig.read(args.config)
    queue = Outbox(settings)
    worker = Sync(queue)
    try:
        with device_lock(settings.data_dir / "sync.lock"):
            print("FaceTech sync ·", settings.store_name, flush=True)
            while True:
                try:
                    worker.run_once()
                except (OSError, sqlite3.Error, ValueError) as exc:
                    logging.error("Local sync setup or storage error (%s)", type(exc).__name__)
                    if args.once:
                        return 1
                if args.once:
                    print(queue.counts())
                    return 0
                time.sleep(2)
    except OSError:
        logging.error("Another sync process is using this device directory or its lock is inaccessible.")
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
