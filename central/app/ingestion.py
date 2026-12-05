"""Device receipts acknowledge only committed events."""
import logging
from datetime import timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.exc import DataError, IntegrityError, OperationalError, TimeoutError

from .auth import device_required
from .changes import submit
from .db import first, now, run, transaction
from .errors import DomainError
from .events import duplicate, fingerprint
from .models import Device
from .purchases import check_member, paid, refunded
from .schemas import EVENT_MODELS, Batch, Coverage, Event, Heartbeat

router = APIRouter(prefix="/api/v1")
logger = logging.getLogger(__name__)


def crossing(db, device, event, payload):
    at = event.occurred_at
    run(db, """INSERT INTO footfall_events
        (device_id, event_id, store_id, direction, counter_revision, occurred_at, business_date)
        VALUES (:device, :id, :store, :direction, :revision, :at, :day)""", device=device.id,
        id=event.event_id, store=device.store.id, direction=payload.direction,
        revision=payload.counter_revision, at=at, day=device.store.day(at))
    return "accepted"


def payload_for_hash(payload):
    data = payload.model_dump(mode="json")
    if isinstance(payload, Coverage) and payload.revision == 1:
        data.pop("revision")  # Preserve receipts written before coverage revisions existed.
    return data


def coverage(db, device, event, payload):
    at = payload.minute_start_utc
    if at.second or at.microsecond or at + timedelta(minutes=1) > event.occurred_at:
        raise DomainError("invalid_coverage_minute")
    params = {"device": device.id, "at": at, "revision": payload.revision}
    contents = fingerprint(payload_for_hash(payload))
    result = run(db, """INSERT INTO footfall_coverage_minute
        (device_id, minute_start_utc, store_id, business_date, processed_seconds, expected_in, expected_out, content_hash, revision)
        VALUES (:device, :at, :store, :day, :seconds, :ins, :outs, :hash, :revision) ON CONFLICT DO NOTHING""",
        **params, store=device.store.id, day=device.store.day(at), seconds=payload.processed_seconds,
        ins=payload.expected_in, outs=payload.expected_out, hash=contents)
    if result.rowcount:
        return "accepted"
    existing = first(db, """SELECT content_hash FROM footfall_coverage_minute
        WHERE device_id = :device AND minute_start_utc = :at AND revision = :revision""", **params)
    return duplicate(existing["content_hash"], contents)


def visit(db, device, event, payload):
    info = check_member(db, device.store, payload.member_check_id, event.occurred_at, purchase=False)
    at = info["verified_at"]
    result = run(db, """INSERT INTO member_visits
        (store_id, chain_id, member_id, business_date, check_id, verified_at)
        VALUES (:store, :chain, :member, :day, :check, :at) ON CONFLICT DO NOTHING""",
        store=device.store.id, chain=device.store.chain_id, member=info["member_id"],
        day=device.store.day(at), check=payload.member_check_id, at=at)
    return "accepted" if result.rowcount else "duplicate"


def queued_change(db, device, event, payload):
    grant = first(db, "SELECT * FROM ft_verified_grant(:id, :at)",
                  id=payload.grant_id, at=event.occurred_at)
    if not grant:
        raise DomainError("work_grant_invalid", 403)
    return submit(db, device.store, payload.change, actor=grant["staff_id"], role=grant["role"],
                  submitted=event.occurred_at, device=device.id, grant=payload.grant_id)


HANDLERS = {
    "footfall.crossed": ("can_count", crossing),
    "footfall.coverage_minute": ("can_count", coverage),
    "member.visit_confirmed": ("can_member", visit),
    "pos.order_paid": ("can_pos", lambda db, device, event, body: paid(db, device.store, body, event.occurred_at)),
    "pos.refund_issued": ("can_pos", lambda db, device, event, body: refunded(db, device.store, body, event.occurred_at)),
    "ops.change_requested": ("can_member", queued_change),
}


def ingest_one(app, device, event):
    capability, handle = HANDLERS[event.type]
    if not getattr(device, capability):
        raise DomainError("event_capability_forbidden", 403)
    payload = EVENT_MODELS[event.type].model_validate(event.payload)
    content = fingerprint([1, event.type, event.occurred_at.isoformat(), payload_for_hash(payload)])
    with transaction(app, "ft_ingest", **device.scope()) as db:
        if event.occurred_at.year < 2000 or event.occurred_at > now(db) + timedelta(minutes=2):
            raise DomainError("event_time_out_of_range")
        result = run(db, """INSERT INTO ingested_events
            (device_id, event_id, store_id, schema_version, content_hash, occurred_at)
            VALUES (:device, :id, :store, 1, :hash, :at) ON CONFLICT DO NOTHING""",
            device=device.id, id=event.event_id, store=device.store.id, hash=content, at=event.occurred_at)
        if result.rowcount:
            return handle(db, device, event, payload)
        previous = first(db, "SELECT content_hash FROM ingested_events WHERE device_id = :device AND event_id = :id",
                         device=device.id, id=event.event_id)
        return duplicate(previous["content_hash"], content)


def event_result(app, device, raw):
    event_id = None
    try:
        if isinstance(raw, dict) and isinstance(raw.get("event_id"), str):
            event_id = UUID(raw["event_id"])
        event = Event.model_validate(raw)
        event_id = event.event_id
        if event.type not in HANDLERS:
            raise DomainError("unknown_event_type")
        return {"event_id": event_id, "status": ingest_one(app, device, event)}
    except ValueError:
        return {"event_id": event_id, "status": "rejected", "reason_code": "invalid_event"}
    except DomainError as exc:
        return {"event_id": event_id, "status": "retry" if exc.retry else "rejected", "reason_code": exc.code}
    except (DataError, IntegrityError):
        logger.warning("Event violated a database constraint: %s", event_id)
        return {"event_id": event_id, "status": "rejected", "reason_code": "constraint_violation"}
    except (OperationalError, TimeoutError):
        return {"event_id": event_id, "status": "retry", "reason_code": "database_unavailable"}


@router.post("/events/batch")
def events_batch(body: Batch, request: Request, device: Device = Depends(device_required)):
    return {"results": [event_result(request.app, device, raw) for raw in body.events]}


@router.post("/devices/heartbeat")
def heartbeat(body: Heartbeat, request: Request, device: Device = Depends(device_required)):
    with transaction(request.app, "ft_ingest", **device.scope()) as db:
        server_time = now(db)
        skew = max(-86400, min(86400, round((body.sent_at - server_time).total_seconds())))
        updated = run(db, """UPDATE devices SET camera_state = :state, last_seen_at = now(),
            last_processed_at = :last, outbox_depth = :depth, clock_skew_seconds = :skew, version = :version
            WHERE id = :id""", state=body.camera_state, last=body.last_processed_at,
            depth=body.outbox_depth, skew=skew, version=body.version, id=device.id)
        if not updated.rowcount:
            raise DomainError("device_auth_required", 401)
    return {"server_time": server_time, "clock_skew_seconds": skew}
