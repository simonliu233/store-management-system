from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import ProgrammingError

from central.app.db import run, use_role
from scripts.seed_demo import identifier

from conftest import api, batch, event


def report(lab, store, role, kind="footfall", **params):
    return api(lab, "GET", f"/stores/{store}/{kind}", role, params=params)


def submit(lab, store, role, kind="footfall.adjust", when=None, **payload):
    fields = {"request_id": str(uuid4()), "kind": kind, "payload": payload, "reason": "驗收申請"}
    if when:
        fields["effective_at"] = when.isoformat()
    reply = api(lab, "POST", f"/stores/{store}/changes", role, json=fields)
    return reply, fields["request_id"]


def decide(lab, store, role, request_id, decision="approve"):
    return api(lab, "POST", f"/stores/{store}/changes/{request_id}/decision", role, json={"decision": decision})


def test_scope_for_all_reports_csv_and_comparison(lab):
    for endpoint in ("footfall", "revenue", "orders", "devices", "visits", "changes",
                     "export.csv?kind=footfall", "export.csv?kind=orders", "export.csv?kind=refunds",
                     "export.csv?kind=revenue", "export.csv?kind=devices", "export.csv?kind=visits"):
        assert report(lab, lab.mk, "mk-manager", endpoint).status_code == 200, endpoint
        assert report(lab, lab.st, "mk-manager", endpoint).status_code == 403, endpoint
        assert report(lab, lab.mk, "st-employee", endpoint).status_code == 403, endpoint
    for store in (lab.mk, lab.st):
        assert report(lab, store, "regional-manager").status_code == 200
    assert report(lab, lab.other_region, "regional-manager").status_code == 403
    assert report(lab, lab.other_region, "headquarters").status_code == 200
    assert report(lab, lab.other_chain, "headquarters").status_code == 403
    assert api(lab, "GET", "/reports/compare", "regional-manager").status_code == 200
    assert api(lab, "GET", "/reports/compare", "mk-manager", params={"store_id": lab.st}).status_code == 403
    assert lab.client.get(f"/api/v1/stores/{lab.mk}/footfall", headers=lab.devices["mk-01"]).status_code == 401


def test_today_only_and_connection_pool_rls(lab):
    old = datetime.now(timezone.utc) - timedelta(days=5)
    today = datetime.now(timezone.utc)
    assert batch(lab, "mk-01", event("footfall.crossed", old, direction="in", counter_revision=1))[0]["status"] == "accepted"
    assert batch(lab, "st-01", event("footfall.crossed", today, direction="out", counter_revision=1))[0]["status"] == "accepted"
    day = old.astimezone(ZoneInfo("Asia/Hong_Kong")).date().isoformat()
    for kind in ("footfall", "orders", "revenue", "visits", "export.csv?kind=footfall"):
        assert report(lab, lab.mk, "mk-employee", kind, **{"from": day}).status_code == 403
    assert report(lab, lab.mk, "mk-employee").status_code == 200
    assert report(lab, lab.mk, "mk-manager", **{"from": day}).status_code == 200

    pooled = create_engine(lab.api_url, pool_size=1, max_overflow=0)
    seen = []
    try:
        for scope, expected in [
            ({"store_id": lab.mk, "staff_id": identifier("staff:mk-manager")}, {lab.mk}),
            ({"store_id": lab.st, "staff_id": identifier("staff:st-manager")}, {lab.st}),
            ({"store_id": lab.mk, "staff_id": identifier("staff:st-manager")}, set()),
            ({"store_id": lab.mk, "staff_id": identifier("staff:mk-employee")}, set()),
            ({}, set()),
        ]:
            with pooled.begin() as db:
                assert run(db, "SELECT current_user").scalar_one() == "ft_api"
                assert run(db, "SELECT ft_setting('store_id')").scalar_one() is None
                use_role(db, "ft_reader", **scope)
                seen.append(run(db, "SELECT pg_backend_pid()").scalar_one())
                visible = run(db, "SELECT DISTINCT store_id FROM footfall_events").scalars()
                assert {str(value) for value in visible} == expected
        assert len(set(seen)) == 1
        with pytest.raises(ProgrammingError), pooled.begin() as db:
            use_role(db, "ft_reader", store_id=lab.mk, staff_id=identifier("staff:regional-manager"))
            run(db, "UPDATE footfall_events SET direction = 'out'")
        with pytest.raises(ProgrammingError), pooled.begin() as db:
            use_role(db, "ft_reader", store_id=lab.mk, staff_id=identifier("staff:regional-manager"))
            run(db, "SELECT ciphertext FROM face_templates")
    finally:
        pooled.dispose()


def test_employee_and_manager_approval_workflows(lab):
    def inbound():
        return report(lab, lab.mk, "mk-manager").json()["rows"][0]["in"]

    original = inbound()
    reply, employee = submit(lab, lab.mk, "mk-employee", in_delta=3, out_delta=0)
    assert reply.status_code == 202, reply.text
    assert inbound() == original
    for wrong in ("regional-manager", "mk-employee", "st-manager", "headquarters"):
        assert decide(lab, lab.mk, wrong, employee).status_code == 403
    assert decide(lab, lab.mk, "mk-manager", employee).status_code == 200
    assert decide(lab, lab.mk, "mk-manager", employee).status_code == 200
    assert decide(lab, lab.mk, "mk-manager", employee, "reject").status_code == 409
    assert inbound() == original + 3

    reply, manager = submit(lab, lab.mk, "mk-manager", in_delta=2, out_delta=0)
    assert reply.status_code == 202
    assert inbound() == original + 3
    assert decide(lab, lab.mk, "mk-manager", manager).status_code == 403
    assert decide(lab, lab.mk, "regional-manager", manager).status_code == 200
    assert inbound() == original + 5
    _, rejected = submit(lab, lab.mk, "mk-employee", in_delta=77, out_delta=0)
    assert decide(lab, lab.mk, "mk-manager", rejected, "reject").status_code == 422
    reason = {"decision": "reject", "note": "數量不符"}
    path = f"/stores/{lab.mk}/changes"
    assert api(lab, "POST", f"{path}/{rejected}/decision", "mk-manager", json=reason).status_code == 200
    rows = api(lab, "GET", path, "mk-manager", params={"status": "rejected"}).json()["rows"]
    assert all(row["status"] == "rejected" for row in rows)
    assert any(row["id"] == rejected and row["review_note"] == reason["note"] for row in rows)
    assert inbound() == original + 5

    old = datetime.now(timezone.utc) - timedelta(days=2)
    reply, _ = submit(lab, lab.mk, "mk-employee", when=old, in_delta=1, out_delta=0)
    assert reply.status_code == 403
    reply, old_id = submit(lab, lab.mk, "mk-manager", when=old, in_delta=4, out_delta=0)
    assert reply.status_code == 202
    assert decide(lab, lab.mk, "regional-manager", old_id).status_code == 200
    for reader in ("regional-manager", "headquarters"):
        reply, _ = submit(lab, lab.mk, reader, in_delta=2, out_delta=0)
        assert reply.status_code == 403


@pytest.mark.parametrize("cookie, ui_header", [("facetech_session", "X-FaceTech-UI"),
                                              ("multistore_ops_session", "X-Ops-UI")])
def test_browser_session_csrf_and_logout(lab, cookie, ui_header):
    with TestClient(lab.client.app) as browser:
        reply = browser.post("/api/v1/auth/login", headers={ui_header: "1"},
                             json={"username": "mk-employee", "password": "invalid"})
        assert reply.status_code == 401
        # Install a test-owned bearer token into the same cookie the UI uses.
        browser.cookies.set(cookie, lab.staff["mk-employee"]["Authorization"].split(" ")[1])
        assert browser.get("/api/v1/me").status_code == 200
        request = {"request_id": str(uuid4()), "kind": "footfall.adjust",
                   "payload": {"in_delta": 1, "out_delta": 0}, "reason": "CSRF regression"}
        assert browser.post(f"/api/v1/stores/{lab.mk}/changes", json=request).status_code == 403
        assert browser.post(f"/api/v1/stores/{lab.mk}/changes", json=request,
                            headers={ui_header: "1"}).status_code == 202
        assert browser.get("/dashboard").headers["cache-control"] == "no-store"



def test_login_throttle_keys_are_uniform_and_source_scoped(lab):
    from central.app.auth import digest

    names = ("mk-employee", "no-demo-account")
    with TestClient(lab.client.app, client=("198.51.100.10", 50100)) as first:
        replies = [first.post("/api/v1/auth/login", json={"username": user, "password": "invalid"})
                   for user in names]
    assert [(reply.status_code, reply.json()) for reply in replies] == [
        (401, {"error": "invalid_credentials"}), (401, {"error": "invalid_credentials"})]
    with TestClient(lab.client.app, client=("198.51.100.11", 50100)) as second:
        reply = second.post("/api/v1/auth/login", json={"username": "mk-employee",
                            "password": lab.passwords["mk-employee"]})
        assert reply.status_code == 200
    keys = [digest(f"login-account:198.51.100.10:{name}") for name in names]
    keys.append(digest("login-account:198.51.100.11:mk-employee"))
    with lab.owner.begin() as db:
        counts = run(db, "SELECT attempts FROM request_limits WHERE key_hash = any(:keys)", keys=keys).scalars()
        assert sorted(counts) == [1, 1, 1]
