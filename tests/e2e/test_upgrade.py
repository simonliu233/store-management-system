"""Build each historical branch from its recorded DDL and upgrade seeded copies."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from psycopg.errors import RaiseException

from central.app.auth import digest, hash_password
from central.app.db import REVISION, run
from central.app.events import fingerprint
from central.app.face_crypto import TemplateKeys
from central.app.main import create_app
from scripts.invite_staff import issue_invite
from scripts.seed_demo import identifier


@contextmanager
def old_database(lab, patch):
    temporary = "store_upgrade_" + uuid4().hex
    cluster = create_engine(lab.owner.url.set(database="postgres"), isolation_level="AUTOCOMMIT", hide_parameters=True)
    with cluster.connect() as db:
        db.exec_driver_sql(f'CREATE DATABASE "{temporary}"')
    owner_url = lab.owner.url.set(database=temporary)
    owner = create_engine(owner_url, hide_parameters=True)
    api = create_engine(lab.api_url.set(database=temporary), hide_parameters=True)
    patch.setenv("FT_MIGRATION_URL", owner_url.render_as_string(hide_password=False))
    patch.setenv("FT_LOCAL_AI_MODEL", "")
    try:
        yield owner, api
    finally:
        api.dispose()
        owner.dispose()
        with cluster.connect() as db:
            db.exec_driver_sql(f'DROP DATABASE "{temporary}" WITH (FORCE)')
        cluster.dispose()


def seed_history(db, initial, password, device_key, vector, event):
    chain, region, member = (identifier(f"upgrade:{name}") for name in ("chain", "region", "member"))
    mk, st = (identifier(f"upgrade:{name}") for name in ("mk", "st"))
    operator = identifier("upgrade:staff")
    device = identifier("upgrade:device")
    run(db, "INSERT INTO chains VALUES (:id, 'Upgrade sample')", id=chain)
    run(db, "INSERT INTO regions VALUES (:id, :chain, 'HK', 'Synthetic region')", id=region, chain=chain)
    for id_value, code in ((mk, "MK"), (st, "ST")):
        run(db, "INSERT INTO stores VALUES (:id, :chain, :region, :code, :code, 'Asia/Hong_Kong', 'HKD')",
            id=id_value, chain=chain, region=region, code=code)
    position_column, position_value = (", position", ", 'store_manager'") if initial != "0006_member_reissue" else ("", "")
    run(db, f"""INSERT INTO staff (id, chain_id, username, password_hash, member_service{position_column})
        VALUES (:staff, :chain, 'upgrade-user', :password, true{position_value})""",
        staff=operator, chain=chain, password=hash_password(password))
    run(db, "INSERT INTO staff_store_roles VALUES (:staff, :chain, 'store_manager', :store, NULL)",
        staff=operator, chain=chain, store=mk)
    invitation = None
    if initial != "0006_member_reissue":
        invitation = issue_invite(db, "employee", chain, store_id=st)
    run(db, "INSERT INTO devices (id, store_id, name) VALUES (:id, :store, 'Upgrade counter')", id=device, store=mk)
    run(db, """INSERT INTO device_credentials (device_id, key_hash, can_count, can_member)
        VALUES (:id, :hash, true, true)""", id=device, hash=digest(device_key))
    run(db, """INSERT INTO members (id, chain_id, member_no, code_hash, display_name, phone_last4)
        VALUES (:id, :chain, 'U001', :hash, 'Migration sample', '0123')""",
        id=member, chain=chain, hash=digest(device_key))
    run(db, """INSERT INTO face_consents (chain_id, member_id, revision, disclosure_version, store_id, staff_id)
        VALUES (:chain, :member, 1, '1', :store, :staff)""", chain=chain, member=member, store=mk, staff=operator)
    keys = TemplateKeys.from_env()
    model = "dlib-128-v1"
    ciphertext = keys.encrypt(vector, chain, member, 1, model)
    run(db, """INSERT INTO face_templates VALUES (:chain, :member, 1, :model, :key, :ciphertext)""",
        chain=chain, member=member, model=model, key=keys.active, ciphertext=ciphertext)
    payload = event["payload"]
    day = datetime.fromisoformat(payload["minute_start_utc"].replace("Z", "+00:00")).astimezone(
        timezone(timedelta(hours=8))).date()
    run(db, """INSERT INTO ingested_events (device_id, event_id, store_id, schema_version, content_hash, occurred_at)
        VALUES (:device, :event, :store, 1, :hash, :at)""", device=device, store=mk, event=event["event_id"],
        hash=fingerprint([1, event["type"], event["occurred_at"], payload]), at=event["occurred_at"])
    run(db, """INSERT INTO footfall_coverage_minute
        (device_id, minute_start_utc, store_id, business_date, processed_seconds, expected_in, expected_out, content_hash)
        VALUES (:device, :minute, :store, :day, 60, 0, 0, :hash)""", device=device, store=mk, day=day,
        minute=payload["minute_start_utc"], hash=fingerprint(payload))
    run(db, """INSERT INTO orders (store_id, pos_order_no, business_date, paid_at, currency, amount_minor, chain_id, content_hash)
        VALUES (:store, 'OLD-001', :day, :at, 'HKD', 1700, :chain, :hash)""",
        store=mk, chain=chain, day=day, at=event["occurred_at"], hash=fingerprint("OLD-001"))
    facts = {"cash": [{"currency": "HKD", "net_minor": 1700}], "payment_count": 1, "refund_count": 0}
    run(db, """INSERT INTO operating_reports
        (id, store_id, cadence, phase, period_start, period_end, cutoff_at, facts)
        VALUES (:id, :store, 'daily', 'snapshot', :start, :end, :cutoff, CAST(:facts AS jsonb))""",
        id=identifier("upgrade:report"), store=mk, start=day, end=day + timedelta(days=1),
        cutoff=event["occurred_at"], facts=json.dumps(facts))
    return mk, st, member, device, invitation


@pytest.mark.parametrize("initial", [None, "0004_staff_registration", "0006_member_reissue"])
def test_upgrade_legacy_and_fresh_databases(lab, monkeypatch, initial):
    when = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=1)
    event = {"event_id": str(uuid4()), "type": "footfall.coverage_minute",
             "occurred_at": (when + timedelta(minutes=1)).isoformat(),
             "payload": {"minute_start_utc": when.isoformat().replace("+00:00", "Z"),
                         "processed_seconds": 60, "expected_in": 0, "expected_out": 0}}
    vector = [i / 256 for i in range(128)]
    key, password = "upgrade-test-device-key-long-enough", "upgrade-test-account-password"
    with old_database(lab, monkeypatch) as (owner, api):
        config = Config("central/alembic.ini")
        command.upgrade(config, initial or "head")
        with owner.begin() as db:
            assert run(db, "SELECT version_num FROM alembic_version").scalars().all() == [initial or REVISION]
            mk, st, member, device, invitation = seed_history(db, initial, password, key, vector, event)
        command.upgrade(config, "head")
        with owner.begin() as db:
            assert run(db, "SELECT version_num FROM alembic_version").scalars().all() == [REVISION]
            assert run(db, "SELECT position, role FROM staff JOIN staff_store_roles ON id = staff_id").one() == (
                "store_manager", "store_manager")
            assert run(db, "SELECT count(*) FROM orders WHERE pos_order_no='OLD-001' AND amount_minor=1700").scalar_one() == 1
            assert run(db, "SELECT revision FROM footfall_coverage_minute").scalar_one() == 1
            stored_report = run(db, """SELECT facts, cash_snapshot IS NOT NULL AS traced FROM operating_reports
                WHERE id=:id""", id=identifier("upgrade:report")).mappings().one()
            assert stored_report["facts"]["cash"] == [{"currency": "HKD", "net_minor": 1700}]
            assert stored_report["traced"] == (initial != "0004_staff_registration")
            stored = run(db, "SELECT * FROM face_templates WHERE member_id=:id", id=member).mappings().one()
            assert TemplateKeys.from_env().decrypt(stored) == tuple(vector)
        with TestClient(create_app(engine=api, local_http=True, hosts=["testserver"])) as client:
            assert client.get("/readyz").status_code == 200
            login = client.post("/api/v1/auth/login", json={"username": "upgrade-user", "password": password})
            assert login.status_code == 200
            auth = {"Authorization": "Bearer " + login.json()["access_token"]}
            assert client.get(f"/api/v1/stores/{mk}/orders", headers=auth).status_code == 200
            assert client.get(f"/api/v1/stores/{st}/orders", headers=auth).status_code == 403
            headers = {**auth, "X-Device-ID": str(device), "X-Device-Key": key}
            latest = {**event, "payload": {**event["payload"], "revision": 1}}
            revised = {**event, "event_id": str(uuid4()),
                       "payload": {**event["payload"], "revision": 2, "processed_seconds": 59}}
            reply = client.post("/api/v1/events/batch", headers=headers,
                                json={"schema_version": 1, "events": [event, latest, revised]})
            assert [r["status"] for r in reply.json()["results"]] == ["duplicate", "duplicate", "accepted"]
            matched = client.post("/api/v1/member-recognition/matches", headers=headers,
                                  json={"model_version": "dlib-128-v1", "embedding": vector})
            assert matched.json()["status"] == "candidate"
            if not invitation:
                with owner.begin() as db:
                    invitation = issue_invite(db, "employee", identifier("upgrade:chain"), store_id=st)
            signup = client.post("/api/v1/auth/register", json={"username": "new-upgrade-staff",
                                 "password": "a-new-test-password", "invitation": invitation, "position": "employee"})
            assert signup.status_code == 201, signup.json()


def test_legacy_unassigned_roles_require_review(lab, monkeypatch):
    with old_database(lab, monkeypatch) as (owner, _api):
        config = Config("central/alembic.ini")
        initial = "0006_member_reissue"
        command.upgrade(config, initial)
        with owner.begin() as db:
            mid = uuid4()
            run(db, "INSERT INTO chains VALUES (:id, 'Old chain')", id=mid)
            run(db, "INSERT INTO staff (id, chain_id, username, password_hash) VALUES (:id, :chain, 'unassigned', 'unused')",
                id=uuid4(), chain=mid)
        with pytest.raises(RaiseException, match="Legacy staff accounts have no role assignment"):
            command.upgrade(config, "head")
        with owner.begin() as db:
            assert run(db, "SELECT version_num FROM alembic_version").scalars().all() == [initial]
            assert run(db, "SELECT count(*) FROM staff WHERE username='unassigned'").scalar_one() == 1
