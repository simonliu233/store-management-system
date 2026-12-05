"""Consent, one-time candidates and a fixed, single-member summary."""
import math
import secrets
from contextlib import contextmanager
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, Request

from .auth import device_required, digest, rate_limit, require_member_device, staff_required
from .db import first, now, run, set_member, transaction
from .errors import DomainError
from .events import fingerprint
from .models import Device, Staff
from .schemas import CheckRequest, Enrollment, FaceSample, NewMember, ReissueCode, Revocation

router = APIRouter(prefix="/api/v1")
MATCH_WINDOW = timedelta(seconds=90)
CHECK_WINDOW = timedelta(minutes=5)
FACE_DISTANCE = 0.48
MIN_DISTANCE_GAP = 0.06


def member_access(request: Request, staff: Staff = Depends(staff_required), device: Device = Depends(device_required)):
    require_member_device(staff, device)
    rate_limit(request.app, f"member:{staff.id}:{device.id}", 30)
    return staff, device


def audit(db, access, action, result, member=None, revision=None):
    staff, device = access
    run(db, """INSERT INTO member_access_audit
        (chain_id, store_id, device_id, staff_id, member_id, action, result, consent_revision)
        VALUES (:chain, :store, :device, :staff, :member, :action, :result, :revision)""",
        chain=staff.chain_id, store=device.store.id, device=device.id, staff=staff.id,
        member=member, action=action, result=result, revision=revision)


@contextmanager
def member_operation(request, access, action):
    staff, device = access
    scope = {**staff.scope(device.store), "device_id": device.id}
    try:
        with transaction(request.app, "ft_members", **scope) as db:
            yield db
    except DomainError as exc:
        with transaction(request.app, "ft_members", **scope) as db:
            audit(db, access, action, exc.code)
        raise


def checked_code(db, chain, code):
    member = first(db, """SELECT id, display_name, member_no, phone_last4, created_at FROM members
        WHERE chain_id = :chain AND code_hash = :hash AND active FOR UPDATE""",
        chain=chain, hash=digest(code))
    if not member:
        raise DomainError("member_code_invalid", 403)
    return member


@router.post("/members", status_code=201)
def create_member(body: NewMember, request: Request, access=Depends(member_access)):
    staff, device = access
    member_id = uuid5(device.id, f"create:{staff.id}:{body.request_id}") if body.request_id else uuid4()
    keys = request.app.state.keys
    scope = fingerprint([str(device.id), str(staff.id), body.model_dump(mode="json")])
    code = keys.issuance_code(keys.active, scope) if body.request_id else secrets.token_urlsafe(32)
    with member_operation(request, access, "create_member") as db:
        inserted = run(db, """INSERT INTO members (id, chain_id, member_no, code_hash, display_name, phone_last4)
            VALUES (:id, :chain, :no, :hash, :name, :last4) ON CONFLICT DO NOTHING""",
            id=member_id, chain=staff.chain_id, no=body.member_no, hash=digest(code),
            name=body.display_name, last4=body.phone_last4)
        if inserted.rowcount:
            audit(db, access, "create_member", "ok", member_id)
        else:
            prior = first(db, """SELECT id, code_hash FROM members WHERE chain_id=:chain AND member_no=:no
                AND active AND created_at > now() - interval '15 minutes'""", chain=staff.chain_id, no=body.member_no)
            if not body.request_id or not prior:
                raise DomainError("member_number_exists", 409)
            for version in keys.issuance_keys:
                code = keys.issuance_code(version, scope)
                if secrets.compare_digest(digest(code), prior["code_hash"]):
                    break
            else:
                raise DomainError("member_number_exists", 409)
            member_id = prior["id"]
            audit(db, access, "create_member", "retry", member_id)
    return {"member_id": member_id, "member_no": body.member_no, "member_code": code}


@router.post("/members/reissue-code")
def reissue_code(body: ReissueCode, request: Request, access=Depends(member_access)):
    staff, device = access
    keys = request.app.state.keys
    scope = fingerprint(["reissue", str(device.id), str(staff.id), body.model_dump(mode="json")])
    versions = [keys.active, *(version for version in keys.issuance_keys if version != keys.active)]
    codes = [keys.issuance_code(version, scope) for version in versions]
    with member_operation(request, access, "reissue_code") as db:
        if staff.role != "store_manager":
            raise DomainError("code_reissue_forbidden", 403)
        result = first(db, """SELECT * FROM ft_reissue_member_code(
            :req, :number, :name, :last4, CAST(:hashes AS text[]))""", req=body.request_id,
            number=body.member_no, name=body.display_name, last4=body.phone_last4, hashes=[digest(code) for code in codes])
        if not result:
            raise DomainError("code_reissue_unavailable", 409)
        audit(db, access, "reissue_code", "retry" if result["replay"] else "ok", result["member_id"])
    return {"member_id": result["member_id"], "member_no": body.member_no, "member_code": codes[result["key_index"] - 1]}


def remove_template(db, member_id):
    run(db, "UPDATE face_consents SET revoked_at = now() WHERE member_id = :id AND revoked_at IS NULL",
        id=member_id)
    run(db, "DELETE FROM face_templates WHERE member_id = :id", id=member_id)


@router.put("/members/{member_id}/face-template")
def enroll(member_id: UUID, body: Enrollment, request: Request, access=Depends(member_access)):
    staff, device = access
    with member_operation(request, access, "enroll") as db:
        member = checked_code(db, staff.chain_id, body.member_code)
        if member["id"] != member_id:
            raise DomainError("member_code_invalid", 403)
        revision = run(db, "SELECT coalesce(max(revision), 0) + 1 FROM face_consents WHERE member_id = :id",
                       id=member_id).scalar_one()
        keys = request.app.state.keys
        encrypted = keys.encrypt(body.embedding, staff.chain_id, member_id, revision, body.model_version)
        remove_template(db, member_id)
        run(db, """INSERT INTO face_consents (chain_id, member_id, revision, disclosure_version, store_id, staff_id)
            VALUES (:chain, :member, :revision, :version, :store, :staff)""", chain=staff.chain_id,
            member=member_id, revision=revision, version=body.consent_version, store=device.store.id, staff=staff.id)
        run(db, """INSERT INTO face_templates (chain_id, member_id, consent_revision, model_version, key_version, ciphertext)
            VALUES (:chain, :member, :revision, :model, :key, :data)""", chain=staff.chain_id,
            member=member_id, revision=revision, model=body.model_version, key=keys.active, data=encrypted)
        audit(db, access, "enroll", "ok", member_id, revision)
    return {"consent_revision": revision}


@router.delete("/members/{member_id}/face-template")
def revoke(member_id: UUID, body: Revocation, request: Request, access=Depends(member_access)):
    staff, _ = access
    with member_operation(request, access, "revoke") as db:
        member = checked_code(db, staff.chain_id, body.member_code)
        if member["id"] != member_id:
            raise DomainError("member_code_invalid", 403)
        remove_template(db, member_id)
        audit(db, access, "revoke", "ok", member_id)
    return {"status": "revoked"}


def candidate(db, staff, sample, keys):
    templates = run(db, """SELECT t.*, m.display_name, m.phone_last4
        FROM face_templates t JOIN members m ON m.id = t.member_id AND m.active
        JOIN face_consents c ON (c.member_id, c.revision) = (t.member_id, t.consent_revision)
        WHERE t.chain_id = :chain AND t.model_version = :model AND c.revoked_at IS NULL""",
        chain=staff.chain_id, model=sample.model_version).mappings()
    best, distance, runner_up = None, float("inf"), float("inf")
    for row in templates:
        value = math.dist(sample.embedding, keys.decrypt(row))
        if value < distance:
            best, distance, runner_up = row, value, distance
        elif value < runner_up:
            runner_up = value
    if distance > FACE_DISTANCE or runner_up - distance < MIN_DISTANCE_GAP:
        return None
    return best


@router.post("/member-recognition/matches")
def matches(body: FaceSample, request: Request, access=Depends(member_access)):
    staff, device = access
    with member_operation(request, access, "match") as db:
        result = candidate(db, staff, body, request.app.state.keys)
        if result is None:
            audit(db, access, "match", "use_member_code")
            return {"status": "use_member_code"}
        token = secrets.token_urlsafe(32)
        expiry = now(db) + MATCH_WINDOW
        member_id, revision = result["member_id"], result["consent_revision"]
        run(db, """INSERT INTO face_match_sessions
            (token_hash, chain_id, store_id, device_id, staff_id, session_hash, member_id, consent_revision, expires_at)
            VALUES (:hash, :chain, :store, :device, :staff, :session, :member, :revision, :expiry)""",
            hash=digest(token), chain=staff.chain_id, store=device.store.id, device=device.id,
            staff=staff.id, session=staff.session_hash, member=member_id, revision=revision, expiry=expiry)
        audit(db, access, "match", "candidate", member_id, revision)
    return {"status": "candidate", "candidate_token": token, "expires_at": expiry,
            "name_hint": result["display_name"][0] + "**", "phone_masked": "****" + result["phone_last4"]}


def consume_candidate(db, token, member):
    row = first(db, """SELECT m.token_hash, m.consent_revision FROM face_match_sessions m
        JOIN face_consents c ON (c.member_id, c.revision) = (m.member_id, m.consent_revision)
        WHERE m.token_hash = :hash AND m.member_id = :member
          AND m.used_at IS NULL AND m.expires_at > now() AND c.revoked_at IS NULL
        FOR UPDATE OF m""", hash=digest(token), member=member)
    if row is None:
        raise DomainError("candidate_invalid", 403)
    run(db, "UPDATE face_match_sessions SET used_at = now() WHERE token_hash = :hash", hash=row["token_hash"])
    return row["consent_revision"]


def read_check(db, condition, value):
    # The column choice never comes from the client.
    key = {"id": "c.id", "request": "c.check_request_id"}[condition]
    return first(db, f"""SELECT c.*, f.revoked_at, m.active, m.display_name, m.member_no, m.phone_last4, m.created_at
        FROM member_checks c JOIN members m ON m.id = c.member_id
        LEFT JOIN face_consents f ON (f.member_id, f.revision) = (c.member_id, c.consent_revision)
        WHERE {key} = :value""", value=value)


def check_is_live(check, instant):
    return (check and check["active"] and check["expires_at"] > instant
            and (check["source"] == "code" or check["revoked_at"] is None))


@router.post("/member-checks")
def confirm(body: CheckRequest, request: Request, access=Depends(member_access)):
    staff, device = access
    source = "face" if body.candidate_token else "code"
    operation = f"check_{source}"
    request_hash = fingerprint(body.model_dump(mode="json"))
    with member_operation(request, access, operation) as db:
        run(db, "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))",
            key=f"check:{device.id}:{body.check_request_id}")
        member_id = checked_code(db, staff.chain_id, body.member_code)["id"]
        existing = read_check(db, "request", body.check_request_id)
        instant = now(db)
        if existing:
            if existing["request_hash"] != request_hash or not check_is_live(existing, instant):
                raise DomainError("check_request_conflict", 409)
            return {"member_check_id": existing["id"], "verified_at": existing["verified_at"],
                    "expires_at": existing["expires_at"], "member_id": member_id}
        revision = consume_candidate(db, body.candidate_token, member_id) if body.candidate_token else None
        check_id, expiry = uuid4(), min(instant + CHECK_WINDOW, staff.expires_at)
        if expiry <= instant:
            raise DomainError("staff_auth_required", 401)
        inserted = run(db, """INSERT INTO member_checks
            (id, chain_id, store_id, device_id, staff_id, session_hash, member_id, consent_revision,
             check_request_id, request_hash, source, verified_at, expires_at)
            VALUES (:id, :chain, :store, :device, :staff, :session, :member, :revision, :request,
                    :hash, :source, :instant, :expiry) ON CONFLICT DO NOTHING""", id=check_id,
            chain=staff.chain_id, store=device.store.id, device=device.id, staff=staff.id,
            session=staff.session_hash, member=member_id, revision=revision, request=body.check_request_id,
            hash=request_hash, source=source, instant=instant, expiry=expiry)
        if not inserted.rowcount:
            raise DomainError("check_request_conflict", 409)
        audit(db, access, operation, "ok", member_id, revision)
    return {"member_check_id": check_id, "verified_at": instant, "expires_at": expiry, "member_id": member_id}


@router.get("/member-checks/{check_id}/summary")
def summary(check_id: UUID, request: Request, access=Depends(member_access)):
    with member_operation(request, access, "summary") as db:
        check = read_check(db, "id", check_id)
        if check:
            run(db, "SELECT id FROM members WHERE id = :id FOR SHARE", id=check["member_id"])
            check = read_check(db, "id", check_id)
        if not check_is_live(check, now(db)):
            raise DomainError("member_check_invalid", 403)
        set_member(db, check["member_id"], check_id)
        totals = list(run(db, """SELECT currency, purchase_count, net_minor, updated_at FROM member_spend_totals
            WHERE chain_id = :chain AND member_id = :member ORDER BY currency""",
            chain=check["chain_id"], member=check["member_id"]).mappings())
        audit(db, access, "summary", "ok", check["member_id"], check["consent_revision"])
    return {"display_name": check["display_name"], "member_no": check["member_no"],
            "phone_masked": "****" + check["phone_last4"], "purchase_count": sum(row["purchase_count"] for row in totals),
            "net_spend": [{"currency": row["currency"], "amount_minor": int(row["net_minor"])} for row in totals],
            "updated_at": max([check["created_at"]] + [row["updated_at"] for row in totals])}
