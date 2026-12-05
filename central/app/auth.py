"""Short-lived staff sessions and independent device credentials."""
import hashlib
import re
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response

from .db import first, now, run, transaction
from .errors import DomainError
from .models import RETAIL_ROLES, Device, Staff, Store
from .schemas import Credentials

router = APIRouter(prefix="/api/v1")
COOKIE = "multistore_ops_session"
LEGACY_COOKIE = "facetech_session"
SESSION_COOKIES = (COOKIE, LEGACY_COOKIE)
TOKEN = re.compile(r"[A-Za-z0-9_-]{24,100}\Z")
SESSION_DURATION = timedelta(hours=8)
GRANT_DURATION = timedelta(minutes=15)
UI_HEADER = "x-ops-ui"
LEGACY_UI_HEADER = "x-facetech-ui"


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    result = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8, p=1, maxmem=64 * 1024**2)
    return salt.hex() + "$" + result.hex()


DUMMY_PASSWORD = hash_password(secrets.token_urlsafe(32))


def password_matches(password, stored):
    return secrets.compare_digest(hash_password(password, bytes.fromhex(stored.split("$", 1)[0])), stored)


def rate_limit(app, key, maximum, window=60):
    with transaction(app) as db:
        attempts = run(db, """INSERT INTO request_limits(key_hash, bucket, attempts)
            VALUES (:key, floor(extract(epoch FROM now()) / :window), 1)
            ON CONFLICT (key_hash) DO UPDATE SET bucket = excluded.bucket,
                attempts = CASE WHEN request_limits.bucket = excluded.bucket
                    THEN least(request_limits.attempts + 1, :maximum + 1) ELSE 1 END
            RETURNING attempts""", key=digest(key), window=window, maximum=maximum).scalar_one()
    if attempts > maximum:
        raise DomainError("rate_limited", 429)


def session_token(request):
    auth = request.headers.get("authorization")
    if auth is None:
        token = request.cookies.get(COOKIE) or request.cookies.get(LEGACY_COOKIE, "")
    else:
        scheme, _, token = auth.partition(" ")
        if scheme.lower() != "bearer":
            return None
    return token if TOKEN.fullmatch(token) else None


def staff_required(request: Request):
    token = session_token(request)
    if not token:
        raise DomainError("staff_auth_required", 401)
    with transaction(request.app) as db:
        row = first(db, """SELECT u.id, u.username, u.chain_id, u.member_service, u.member_audit,
                    r.role, r.store_id, r.region_id, s.token_hash AS session_hash, s.expires_at
            FROM staff_sessions s JOIN staff u ON u.id = s.staff_id
            JOIN staff_store_roles r ON r.staff_id = s.staff_id
            WHERE s.token_hash = :token AND s.expires_at > now()
              AND s.revoked_at IS NULL AND u.active""", token=digest(token))
    if row is None:
        raise DomainError("staff_auth_required", 401)
    return Staff(**row)


def device_required(request: Request):
    try:
        device_id = UUID(request.headers.get("x-device-id", ""))
    except ValueError as exc:
        raise DomainError("device_auth_required", 401) from exc
    key = request.headers.get("x-device-key", "")
    if not TOKEN.fullmatch(key):
        raise DomainError("device_auth_required", 401)
    with transaction(request.app) as db:
        row = first(db, """SELECT s.*, k.key_hash, k.can_count, k.can_member, k.can_pos
            FROM devices d JOIN device_credentials k ON k.device_id = d.id JOIN stores s ON s.id = d.store_id
            WHERE d.id = :device AND k.active""", device=device_id)
    if not row or not secrets.compare_digest(row["key_hash"], digest(key)):
        raise DomainError("device_auth_required", 401)
    store = Store(**{name: row[name] for name in Store.__dataclass_fields__})
    return Device(device_id, store, row["can_count"], row["can_member"], row["can_pos"])


def store_required(request: Request, store_id: UUID, staff: Staff = Depends(staff_required)):
    with transaction(request.app) as db:
        row = first(db, "SELECT * FROM stores WHERE id = :id AND chain_id = :chain",
                    id=store_id, chain=staff.chain_id)
    if not row or not staff.sees(Store(**row)):
        raise DomainError("store_forbidden", 403)
    return Store(**row)


def store_list(app, staff):
    with transaction(app) as db:
        rows = run(db, "SELECT * FROM stores WHERE chain_id = :chain ORDER BY code",
                   chain=staff.chain_id).mappings()
        return [store for row in rows if staff.sees(store := Store(**row))]


def require_member_device(staff, device):
    if staff.role not in RETAIL_ROLES or not staff.member_service or not device.can_member or not staff.sees(device.store):
        raise DomainError("member_device_forbidden", 403)


def is_ui_request(request):
    return any(request.headers.get(name) == "1" for name in (UI_HEADER, LEGACY_UI_HEADER))


@router.post("/auth/login")
def login(body: Credentials, request: Request, response: Response):
    ip = request.client.host if request.client else "unknown"
    rate_limit(request.app, f"login:{ip}", 30)
    username = body.username.lower()
    rate_limit(request.app, f"login-account:{ip}:{username}", 10)
    with transaction(request.app) as db:
        user = first(db, """SELECT u.id, u.active, u.password_hash, r.role
            FROM staff u JOIN staff_store_roles r ON r.staff_id = u.id WHERE u.username = :name""", name=username)
    if not password_matches(body.password, user["password_hash"] if user else DUMMY_PASSWORD) or not user or not user["active"]:
        raise DomainError("invalid_credentials", 401)
    token = secrets.token_urlsafe(32)
    with transaction(request.app) as db:
        expiry = now(db) + SESSION_DURATION
        run(db, "INSERT INTO staff_sessions (token_hash, staff_id, expires_at) VALUES (:hash, :id, :expires)",
            hash=digest(token), id=user["id"], expires=expiry)
    profile = {"username": username, "role": user["role"], "expires_at": expiry}
    if is_ui_request(request):
        response.set_cookie(COOKIE, token, max_age=int(SESSION_DURATION.total_seconds()),
                            httponly=True, secure=not request.app.state.local_http, samesite="strict")
        return profile
    return {**profile, "access_token": token}


@router.post("/auth/logout")
def logout(request: Request, response: Response, staff: Staff = Depends(staff_required)):
    with transaction(request.app) as db:
        run(db, "UPDATE staff_sessions SET revoked_at = now() WHERE token_hash = :token",
            token=staff.session_hash)
    for cookie in SESSION_COOKIES:
        response.delete_cookie(cookie, secure=not request.app.state.local_http, httponly=True, samesite="strict")
    return {"status": "signed_out"}


@router.get("/me")
def me(request: Request, staff: Staff = Depends(staff_required)):
    return {"username": staff.username, "role": staff.role, "member_service": staff.member_service,
            "member_audit": staff.member_audit, "expires_at": staff.expires_at,
            "stores": store_list(request.app, staff)}


@router.post("/devices/work-grant")
def work_grant(request: Request, staff: Staff = Depends(staff_required),
               device: Device = Depends(device_required)):
    if staff.role not in RETAIL_ROLES or not device.can_member or not staff.sees(device.store):
        raise DomainError("store_forbidden", 403)
    with transaction(request.app) as db:
        issued = now(db)
        expiry = min(staff.expires_at, issued + GRANT_DURATION)
        if expiry <= issued:
            raise DomainError("staff_auth_required", 401)
        grant = uuid4()
        run(db, """INSERT INTO work_grants
            (id, store_id, device_id, staff_id, session_hash, role, issued_at, expires_at)
            VALUES (:id, :store, :device, :staff, :session, :role, :issued, :expires)""",
            id=grant, store=device.store.id, device=device.id, staff=staff.id,
            session=staff.session_hash, role=staff.role, issued=issued, expires=expiry)
    return {"grant_id": grant, "issued_at": issued, "expires_at": expiry, "store_id": device.store.id}
