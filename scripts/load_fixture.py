"""Prepare and reconcile JMeter events in one isolated benchmark store."""
import argparse
import csv
import json
import math
import os
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine

from central.app.auth import digest, hash_password
from central.app.db import run

from .init_demo import private_write
from .local_http import client

ZONE = ZoneInfo("Asia/Hong_Kong")


def prepare(engine, directory):
    path = directory / "fixtures.json"
    if path.exists() or list(directory.glob("sent-*.txt")):
        raise SystemExit("Choose a fresh benchmark directory.")
    chain, region, store, staff = (uuid4() for _ in range(4))
    source = [{"id": str(uuid4()), "key": secrets.token_urlsafe(32)} for _ in range(10)]
    username, password = "load-" + staff.hex[:10], secrets.token_urlsafe(24)
    with engine.begin() as db:
        run(db, "INSERT INTO chains VALUES (:id, 'Load verification')", id=chain)
        run(db, "INSERT INTO regions VALUES (:id, :chain, 'TEST', 'Load region')", id=region, chain=chain)
        run(db, """INSERT INTO stores VALUES (:id, :chain, :region, 'LOAD', 'Load store',
            'Asia/Hong_Kong', 'HKD')""", id=store, chain=chain, region=region)
        run(db, "INSERT INTO staff (id, chain_id, username, password_hash, position) VALUES (:id,:chain,:name,:pass,'headquarters')",
            id=staff, chain=chain, name=username, **{"pass": hash_password(password)})
        run(db, "INSERT INTO staff_store_roles (staff_id,chain_id,role) VALUES (:staff,:chain,'headquarters')",
            staff=staff, chain=chain)
        for i, device in enumerate(source, start=1):
            device_id = UUID(device["id"])
            run(db, "INSERT INTO devices (id,store_id,name) VALUES (:id,:store,:name)",
                id=device_id, store=store, name=f"Load counter {i}")
            run(db, "INSERT INTO device_credentials (device_id,key_hash,can_count) VALUES (:id,:hash,true)",
                id=device_id, hash=digest(device["key"]))
    fixture = {"store_id": str(store), "devices": source, "username": username, "password": password,
               "start_date": datetime.now(ZONE).date().isoformat()}
    private_write(path, json.dumps(fixture) + "\n", exclusive=True)
    print("Prepared 10 benchmark devices.")


def reconcile(engine, directory, port):
    fixture = json.loads((directory / "fixtures.json").read_text(encoding="utf-8"))
    device_ids = [UUID(device["id"]) for device in fixture["devices"]]
    lines = [value for file in directory.glob("sent-*.txt") for value in file.read_text(encoding="utf-8").splitlines()]
    with (directory / "results.jtl").open(encoding="utf-8-sig", newline="") as handle:
        calls = list(csv.DictReader(handle))
    assert calls and len(lines) == 10 * len(calls) and len(set(lines)) == len(lines)
    first_device = fixture["devices"][0]
    sample = json.loads((directory / "sample-0.json").read_text(encoding="utf-8"))
    replay = client(port, "/events/batch", sample,
                    {"X-Device-ID": first_device["id"], "X-Device-Key": first_device["key"]})
    assert {row["status"] for row in replay["results"]} == {"duplicate"}
    with engine.begin() as db:
        stored = {str(row) for row in run(db, "SELECT event_id FROM footfall_events WHERE device_id = any(:ids)",
                                         ids=device_ids).scalars()}
        receipts = {str(row) for row in run(db, "SELECT event_id FROM ingested_events WHERE device_id = any(:ids)",
                                           ids=device_ids).scalars()}
    assert set(lines) == stored == receipts
    auth = client(port, "/auth/login", {"username": fixture["username"], "password": fixture["password"]})
    end = datetime.now(ZONE).date() + timedelta(days=1)
    report = client(port, f"/stores/{fixture['store_id']}/footfall?from={fixture['start_date']}&to={end}",
                    headers={"Authorization": "Bearer " + auth["access_token"]})
    assert sum(row["in"] + row["out"] for row in report["rows"]) == len(stored)
    timings = sorted(int(row["elapsed"]) for row in calls)
    errors = sum(row["success"] != "true" for row in calls)
    p95 = timings[math.ceil(.95 * len(timings)) - 1]
    print(json.dumps({"batches": len(calls), "events": len(stored), "p95_ms": p95,
                      "errors": errors, "error_rate_percent": round(100 * errors / len(calls), 3),
                      "duplicate_replay": len(replay["results"]), "exact_set_match": True}))
    if errors or p95 >= 500:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "check"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--port", type=int, default=8000)
    options = parser.parse_args()
    if os.getenv("FT_ENABLE_DEMO") != "1":
        parser.error("Use only an isolated local demo database with FT_ENABLE_DEMO=1.")
    directory = options.directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    engine = create_engine(os.environ["FT_MIGRATION_URL"], hide_parameters=True)
    if options.command == "prepare":
        prepare(engine, directory)
    else:
        reconcile(engine, directory, options.port)
    engine.dispose()


if __name__ == "__main__":
    main()
