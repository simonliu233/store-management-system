"""Request, review and apply staff changes without rewriting source events."""
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from .db import first, now, run, use_role
from .errors import DomainError
from .events import canonical, fingerprint
from .models import RETAIL_ROLES, REVIEWER_BY_AUTHOR
from .purchases import paid, refunded, returned
from .schemas import CHANGES

PUBLIC_FIELDS = """id, store_id, submitted_by, submitted_role, submitted_at, effective_at, business_date,
    kind, payload - 'member_check_id' AS payload, reason, status, reviewed_by, reviewed_at, review_note"""


def validated_payload(change):
    try:
        return CHANGES[change.kind].model_validate(change.payload)
    except ValidationError as exc:
        raise DomainError("invalid_change") from exc


def submit(db, store, change, *, actor, role, submitted, device=None, grant=None):
    if role not in RETAIL_ROLES:
        raise DomainError("submission_forbidden", 403)
    payload = validated_payload(change)
    at = change.effective_at or submitted
    target_day = store.day(at)
    if at > submitted or at.year < 2000:
        raise DomainError("invalid_effective_time")
    if role == "employee" and target_day != store.day(submitted):
        raise DomainError("employee_today_only", 403)
    if change.kind == "footfall.adjust":
        if not (payload.in_delta or payload.out_delta):
            raise DomainError("empty_adjustment")
    elif change.kind in {"pos.order_paid", "pos.refund_issued"} and payload.currency != store.currency:
        raise DomainError("currency_mismatch")
    if change.kind == "pos.order_paid" and payload.member_check_id and not device:
        raise DomainError("member_device_required", 403)

    use_role(db, "ft_change", store_id=store.id, chain_id=store.chain_id, staff_id=actor,
             device_id=device, grant_id=grant)
    hash_value = fingerprint(change.model_dump(mode="json"))
    result = run(db, """INSERT INTO change_requests
        (id, store_id, source_device_id, submitted_by, submitted_role, submitted_at, effective_at,
         business_date, kind, payload, request_hash, reason)
        VALUES (:id, :store, :device, :actor, :role, :submitted, :at, :day, :kind,
                CAST(:payload AS jsonb), :hash, :reason)
        ON CONFLICT DO NOTHING""", id=change.request_id, store=store.id, device=device,
        actor=actor, role=role, submitted=submitted, at=at, day=target_day, kind=change.kind,
        payload=canonical(payload.model_dump(mode="json")), hash=hash_value, reason=change.reason)
    if result.rowcount:
        if not device and change.kind == "pos.refund_issued":
            order = first(db, "SELECT paid_at FROM orders WHERE store_id=:store AND pos_order_no=:no",
                          store=store.id, no=payload.pos_order_no)
            # An employee cannot read prior-day tickets. The existing reviewer checks that scope.
            if not order and role != "employee":
                raise DomainError("order_not_available", 409)
            if order and at < order["paid_at"]:
                raise DomainError("refund_before_payment")
        return "accepted"
    previous = first(db, """SELECT request_hash, source_device_id FROM change_requests
        WHERE id = :id AND store_id = :store AND submitted_by = :actor""",
        id=change.request_id, store=store.id, actor=actor)
    if not previous or previous["request_hash"] != hash_value or previous["source_device_id"] != device:
        raise DomainError("content_conflict", 409)
    return "duplicate"


def adjust_counts(db, store, request, payload):
    at = request["effective_at"]
    start = at.astimezone(ZoneInfo(store.timezone)).replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    end = start + timedelta(hours=1)
    # All approvals for the same store/hour are serialized before checking the new counts.
    run(db, "SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))",
        key=f"count:{store.id}:{start.isoformat()}")
    row = first(db, """SELECT
        (SELECT count(*) FROM footfall_events
            WHERE store_id = :store AND occurred_at >= :start AND occurred_at < :end AND direction = 'in')
        + (SELECT coalesce(sum(in_delta), 0) FROM footfall_adjustments
            WHERE store_id = :store AND effective_at >= :start AND effective_at < :end) AS ins,
        (SELECT count(*) FROM footfall_events
            WHERE store_id = :store AND occurred_at >= :start AND occurred_at < :end AND direction = 'out')
        + (SELECT coalesce(sum(out_delta), 0) FROM footfall_adjustments
            WHERE store_id = :store AND effective_at >= :start AND effective_at < :end) AS outs""",
        store=store.id, start=start, end=end)
    if row["ins"] + payload.in_delta < 0 or row["outs"] + payload.out_delta < 0:
        raise DomainError("negative_footfall", 409)
    run(db, """INSERT INTO footfall_adjustments
        (change_id, store_id, business_date, effective_at, in_delta, out_delta)
        VALUES (:id, :store, :day, :at, :ins, :outs)""",
        id=request["id"], store=store.id, day=request["business_date"], at=at,
        ins=payload.in_delta, outs=payload.out_delta)


def review(db, store, staff, request_id, decision):
    use_role(db, "ft_change", **staff.scope(store), change_id=request_id)
    request = first(db, "SELECT * FROM change_requests WHERE id = :id AND store_id = :store",
                    id=request_id, store=store.id)
    if not request or REVIEWER_BY_AUTHOR.get(request["submitted_role"]) != staff.role or request["submitted_by"] == staff.id:
        raise DomainError("review_forbidden", 403)
    status = "approved" if decision.decision == "approve" else "rejected"
    if status == "rejected" and request["status"] == "pending" and not decision.note.strip():
        raise DomainError("rejection_reason_required", 422)
    function_result = run(db, """UPDATE change_requests
        SET status = :status, reviewed_by = :actor, reviewed_at = now(), review_note = :note
        WHERE id = :id AND store_id = :store AND status = 'pending'""",
        status=status, actor=staff.id, note=decision.note, id=request_id, store=store.id)
    if not function_result.rowcount:
        current = first(db, "SELECT status FROM change_requests WHERE id = :id", id=request_id)
        if current and current["status"] == status:
            return status
        raise DomainError("already_reviewed", 409)
    if status == "rejected":
        return status
    if run(db, "SELECT ft_staff_role(:store, :author)", store=store.id,
           author=request["submitted_by"]).scalar_one() != request["submitted_role"]:
        raise DomainError("author_scope_changed", 409)
    use_role(db, "ft_change", **staff.scope(store), change_id=request_id, device_id=request["source_device_id"])
    kind = request["kind"]
    body = CHANGES[kind].model_validate(request["payload"])
    at = request["effective_at"]
    if kind == "footfall.adjust":
        adjust_counts(db, store, request, body)
    elif kind == "pos.order_paid":
        paid(db, store, body, at, change_id=request_id, actor=request["submitted_by"])
    elif kind == "pos.refund_issued":
        day = request["business_date"] if request["submitted_role"] == "employee" else None
        refunded(db, store, body, at, change_id=request_id, employee_day=day)
    else:
        returned(db, store, body, at, change_id=request_id)
    return status


def current_submission(db, store, staff, change):
    return submit(db, store, change, actor=staff.id, role=staff.role, submitted=now(db))
