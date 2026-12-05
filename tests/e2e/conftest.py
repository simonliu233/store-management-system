"""Real PostgreSQL integration sandbox. The run owns one fresh database."""
import os
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url

from central.app.db import run
from central.app.main import create_app
from scripts.seed_demo import credentials, identifier, seed


@pytest.fixture(scope="session")
def lab(tmp_path_factory):
    if os.getenv("FT_TEST_DATABASE") != "1":
        pytest.skip("Set FT_TEST_DATABASE=1 with URLs for an isolated PostgreSQL test cluster.")
    owner_url = make_url(os.environ["FT_MIGRATION_URL"])
    api_url = make_url(os.environ["FT_DATABASE_URL"])
    database = "facetech_test_" + uuid4().hex
    cluster = create_engine(owner_url.set(database="postgres"), isolation_level="AUTOCOMMIT",
                            hide_parameters=True)
    with cluster.connect() as db:
        db.exec_driver_sql(f'CREATE DATABASE "{database}"')
    owner_url = owner_url.set(database=database)
    api_url = api_url.set(database=database)
    owner = create_engine(owner_url, hide_parameters=True)
    engine = create_engine(api_url, hide_parameters=True)
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("FT_MIGRATION_URL", owner_url.render_as_string(hide_password=False))
            command.upgrade(Config("central/alembic.ini"), "head")
        data = credentials(tmp_path_factory.mktemp("demo-accounts"))
        demo_chain = identifier("chain:demo")
        distant_region, other_chain, other_region = (uuid4() for _ in range(3))
        out_of_region, out_of_chain = uuid4(), uuid4()
        with owner.begin() as db:
            seed(db, data)
            # Replay fixtures span historical business dates predating this ephemeral database.
            run(db, "UPDATE counter_history SET effective_minute='2000-01-01T00:00:00Z'")
            run(db, "INSERT INTO chains VALUES (:id, 'Other chain')", id=other_chain)
            for region, chain in ((distant_region, demo_chain), (other_region, other_chain)):
                run(db, "INSERT INTO regions VALUES (:id, :chain, 'OTHER', 'Other region')", id=region, chain=chain)
            for store, region, chain in ((out_of_region, distant_region, demo_chain),
                                         (out_of_chain, other_region, other_chain)):
                run(db, """INSERT INTO stores VALUES (:id, :chain, :region, 'OUT', 'Other store',
                    'Asia/Hong_Kong', 'HKD')""", id=store, chain=chain, region=region)
        app = create_app(engine=engine, local_http=True, hosts=["testserver"])
        with TestClient(app) as client:
            assert client.get("/readyz").status_code == 200
            staff = {}
            for name, password in data["staff"].items():
                reply = client.post("/api/v1/auth/login", json={"username": name, "password": password})
                assert reply.status_code == 200
                staff[name] = {"Authorization": "Bearer " + reply.json()["access_token"]}
            devices = {name: {"X-Device-ID": str(identifier("device:" + name)), "X-Device-Key": key}
                       for name, key in data["devices"].items()}
            yield SimpleNamespace(client=client, engine=engine, owner=owner, api_url=api_url, staff=staff,
                                  devices=devices, passwords=data["staff"], member=data["member"], mk=str(identifier("store:mk")),
                                  st=str(identifier("store:st")), other_region=str(out_of_region),
                                  other_chain=str(out_of_chain))
    finally:
        engine.dispose()
        owner.dispose()
        with cluster.connect() as db:
            db.exec_driver_sql(f'DROP DATABASE "{database}" WITH (FORCE)')
        cluster.dispose()


def event(kind, at=None, **payload):
    instant = at or datetime.now(timezone.utc)
    return {"event_id": str(uuid4()), "type": kind, "occurred_at": instant.isoformat(), "payload": payload}


def batch(lab, name, *events):
    response = lab.client.post("/api/v1/events/batch", headers=lab.devices[name],
                               json={"schema_version": 1, "events": list(events)})
    assert response.status_code == 200, response.text
    return response.json()["results"]


def api(lab, method, path, role, device=None, **options):
    headers = lab.staff[role].copy()
    if device:
        headers.update(lab.devices[device])
    return lab.client.request(method, "/api/v1" + path, headers=headers, **options)
