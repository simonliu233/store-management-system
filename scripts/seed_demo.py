"""Seed two stores and save distinct demo-device credentials locally."""
import json
import os
import secrets
from pathlib import Path
from uuid import UUID, uuid5

from sqlalchemy import create_engine

from central.app.auth import digest, hash_password
from central.app.db import run

from .init_demo import private_write

NAMESPACE = UUID("d4afa40c-8f76-4ea4-9025-5b8155f030d2")
STORES = {"mk": "旺角", "st": "沙田"}
STAFF = {
    "mk-employee": ("employee", "mk"),
    "mk-manager": ("store_manager", "mk"),
    "st-employee": ("employee", "st"),
    "st-manager": ("store_manager", "st"),
    "regional-manager": ("regional_manager", None),
    "headquarters": ("headquarters", None),
}
DEVICES = {f"{code}-{suffix}": (code, suffix == "pos-01")
           for code in STORES for suffix in ("01", "pos-01")}


def identifier(name):
    return uuid5(NAMESPACE, name)


def credentials(root):
    path = root / "accounts.json"
    if not path.exists():
        data = {"staff": {name: secrets.token_urlsafe(24) for name in STAFF},
                "devices": {name: secrets.token_urlsafe(32) for name in DEVICES},
                "member": {"id": str(identifier("member:A")), "code": secrets.token_urlsafe(32)}}
        try:
            private_write(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n", exclusive=True)
        except FileExistsError:
            pass
    return json.loads(path.read_text(encoding="utf-8"))


def seed(db, data):
    chain, region = identifier("chain:demo"), identifier("region:hk")
    run(db, "SELECT pg_advisory_xact_lock(hashtextextended('facetech:demo-seed', 0))")
    run(db, "INSERT INTO chains VALUES (:id, :name) ON CONFLICT DO NOTHING", id=chain, name="店鋪管理系統示範連鎖")
    run(db, "INSERT INTO regions VALUES (:id, :chain, 'HK', :name) ON CONFLICT DO NOTHING",
        id=region, chain=chain, name="香港示範區")
    for code, name in STORES.items():
        run(db, """INSERT INTO stores VALUES (:id, :chain, :region, :code, :name, 'Asia/Hong_Kong', 'HKD')
            ON CONFLICT DO NOTHING""", id=identifier("store:" + code), chain=chain, region=region,
            code=code.upper(), name=name)
    for username, (role, code) in STAFF.items():
        staff = identifier("staff:" + username)
        run(db, """INSERT INTO staff (id, chain_id, username, password_hash, position, member_service, member_audit)
            VALUES (:id, :chain, :name, :pw, :position, :member, :audit) ON CONFLICT DO NOTHING""",
            id=staff, chain=chain, name=username, pw=hash_password(data["staff"][username]),
            position=role, member=code is not None, audit=role == "headquarters")
        run(db, """INSERT INTO staff_store_roles VALUES (:staff, :chain, :role, :store, :region)
            ON CONFLICT DO NOTHING""", staff=staff, chain=chain, role=role,
            store=identifier("store:" + code) if code else None, region=region if role == "regional_manager" else None)
    for name, (code, pos) in DEVICES.items():
        device, store = identifier("device:" + name), identifier("store:" + code)
        run(db, """INSERT INTO devices (id, store_id, name) VALUES (:id, :store, :name) ON CONFLICT DO NOTHING""",
            id=device, store=store, name=f"{STORES[code]} {'POS 測試端' if pos else '門店櫃位'}")
        run(db, """INSERT INTO device_credentials (device_id, key_hash, can_count, can_member, can_pos)
            VALUES (:id, :key, :counter, true, :pos) ON CONFLICT DO NOTHING""",
            id=device, key=digest(data["devices"][name]), counter=not pos, pos=pos)
    run(db, """INSERT INTO members (id, chain_id, member_no, code_hash, display_name, phone_last4)
        VALUES (:id, :chain, 'M0001', :hash, :name, '1234') ON CONFLICT DO NOTHING""",
        id=UUID(data["member"]["id"]), chain=chain, hash=digest(data["member"]["code"]), name="測試會員 A")


def configure(root, data, url):
    for name, (code, pos) in DEVICES.items():
        key_file = root / (name + ".key")
        if not key_file.exists():
            private_write(key_file, data["devices"][name] + "\n", exclusive=True)
        values = {"device_id": str(identifier("device:" + name)), "store_id": str(identifier("store:" + code)),
                  "store_name": STORES[code], "central_url": url, "device_key_file": name + ".key",
                  "data_dir": "edge-" + name, "timezone": "Asia/Hong_Kong", "currency": "HKD",
                  "forward_is_entry": True, "counter_revision": 1, "demo_pos_source": pos, "demo_frames": not pos}
        config_file = root / (name + ".json")
        if not config_file.exists():
            private_write(config_file, json.dumps(values, ensure_ascii=False, indent=2) + "\n", exclusive=True)


def main():
    if os.getenv("FT_ENABLE_DEMO") != "1":
        raise SystemExit("FT_ENABLE_DEMO=1 is required; seed only a demo database.")
    root = Path(os.getenv("FT_DEMO_DIR", ".local/demo")).resolve()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = credentials(root)
    engine = create_engine(os.environ["FT_MIGRATION_URL"], hide_parameters=True)
    with engine.begin() as db:
        seed(db, data)
    engine.dispose()
    configure(root, data, os.getenv("FT_DEMO_CENTRAL_URL", "http://127.0.0.1:8010"))
    print("Demo accounts and device configuration saved in", root)


if __name__ == "__main__":
    main()
