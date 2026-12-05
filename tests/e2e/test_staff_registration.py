"""Registration uses independent identity records, immutable positions and scoped invitations."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError

from central.app.auth import digest
from central.app.db import run, transaction
from scripts.invite_staff import issue_invite
from scripts.seed_demo import identifier

REGISTER = "/api/v1/auth/register"


def invite(lab, role="employee", **scope):
    with lab.owner.begin() as db:
        return issue_invite(db, role, identifier("chain:demo"), **scope)


def payload(code, role, name=None):
    return {"invitation": code, "username": name or ("hire-" + uuid4().hex),
            "password": "Demo account test 4027", "position": role}


def session(lab, fields):
    reply = lab.client.post("/api/v1/auth/login", json={key: fields[key] for key in ("username", "password")})
    assert reply.status_code == 200, reply.text
    return {"Authorization": "Bearer " + reply.json()["access_token"]}


def test_signup_page_and_store_employee_isolation(lab):
    dashboard = lab.client.get("/dashboard")
    assert dashboard.status_code == 200 and 'href="/register"' in dashboard.text
    page = lab.client.get("/register")
    assert page.status_code == 200 and page.headers["Cache-Control"] == "no-store"
    assert 'name="position"' in page.text and 'value="regional_manager"' in page.text

    code = invite(lab, store_id=UUID(lab.mk))
    fields = payload(code, "employee", name="Hire-" + uuid4().hex)
    assert lab.client.post(REGISTER, json={**fields, "position": "regional_manager"}).status_code == 403
    registered = lab.client.post(REGISTER, json=fields)
    assert registered.status_code == 201
    assert registered.json() == {"position": "employee", "username": fields["username"].lower()}
    assert "set-cookie" not in registered.headers
    assert lab.client.post(REGISTER, json={**fields, "username": "another-hire"}).status_code == 403

    headers = session(lab, fields)
    profile = lab.client.get("/api/v1/me", headers=headers).json()
    assert profile["role"] == "employee" and not profile["member_service"]
    assert [store["id"] for store in profile["stores"]] == [lab.mk]
    assert lab.client.get(f"/api/v1/stores/{lab.st}/revenue", headers=headers).status_code == 403
    previous = (date.today() - timedelta(days=2)).isoformat()
    assert lab.client.get(f"/api/v1/stores/{lab.mk}/revenue", headers=headers,
                          params={"from": previous}).status_code == 403
    assert lab.client.get(f"/api/v1/stores/{lab.mk}/closing-reports", headers=headers).status_code == 403

    with lab.owner.begin() as db:
        saved = run(db, """SELECT s.password_hash, i.code_hash, i.used_at FROM staff s JOIN staff_invitations i
            ON i.used_by = s.id WHERE s.username = :name""", name=fields["username"].lower()).one()
    assert saved.password_hash != fields["password"] and saved.code_hash == digest(code) and saved.used_at


@pytest.mark.parametrize(("role", "scope", "stores"), [
    ("store_manager", {"store_id": identifier("store:mk"), "member_service": True}, {"mk"}),
    ("regional_manager", {"region_id": identifier("region:hk")}, {"mk", "st"}),
    ("headquarters", {}, {"mk", "st", "other_region"}),
])
def test_invite_assigns_the_validated_role_and_scope(lab, role, scope, stores):
    fields = payload(invite(lab, role, **scope), role)
    assert lab.client.post(REGISTER, json=fields).status_code == 201
    headers = session(lab, fields)
    profile = lab.client.get("/api/v1/me", headers=headers).json()
    assert profile["role"] == role
    assert {store["id"] for store in profile["stores"]} == {getattr(lab, name) for name in stores}
    assert profile["member_service"] == scope.get("member_service", False)
    assert not profile["member_audit"]
    assert lab.client.patch("/api/v1/me", json={"role": "regional_manager"}, headers=headers).status_code == 405
    staff_id = run_for_actor(lab, fields["username"])
    other_role = "employee" if role == "store_manager" else "store_manager"
    with pytest.raises(IntegrityError), lab.owner.begin() as db:
        run(db, "UPDATE staff SET position = :role WHERE id = :id", role=other_role, id=staff_id)
    if role == "store_manager":
        with pytest.raises(IntegrityError), lab.owner.begin() as db:
            run(db, "UPDATE staff_store_roles SET role = 'employee' WHERE staff_id = :id", id=staff_id)


def run_for_actor(lab, username):
    with lab.owner.begin() as db:
        return run(db, "SELECT id FROM staff WHERE username = :name", name=username).scalar_one()


def test_expired_revoked_and_duplicate_attempts_leave_invite_state_consistent(lab):
    role = "employee"
    store = UUID(lab.st)
    expired = invite(lab, store_id=store)
    revoked = invite(lab, store_id=store)
    with lab.owner.begin() as db:
        run(db, """UPDATE staff_invitations SET created_at = now() - interval '2 hours',
            expires_at = now() - interval '1 hour' WHERE code_hash = :code""", code=digest(expired))
        run(db, "UPDATE staff_invitations SET revoked_at = now() WHERE code_hash = :code", code=digest(revoked))
    for code in (expired, revoked):
        assert lab.client.post(REGISTER, json=payload(code, role)).status_code == 403

    usable = invite(lab, store_id=store)
    assert lab.client.post(REGISTER, json=payload(usable, role, "MK-EMPLOYEE")).status_code == 409
    assert lab.client.post(REGISTER, json=payload(usable, role)).status_code == 201
    with pytest.raises(DBAPIError):
        with transaction(lab.client.app, "ft_register") as db:
            run(db, "SELECT code_hash FROM staff_invitations")
    with pytest.raises(DBAPIError):
        with transaction(lab.client.app, "ft_auth") as db:
            run(db, "SELECT public.ft_register_staff(:id, :invite, 'test-user', 'invalid', 'employee')",
                id=uuid4(), invite="0" * 64)


def test_two_simultaneous_signups_redeem_one_invitation_once(lab):
    code = invite(lab, store_id=UUID(lab.mk))

    def register(_):
        return lab.client.post(REGISTER, json=payload(code, "employee")).status_code

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert sorted(workers.map(register, range(2))) == [201, 403]
