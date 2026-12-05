"""Operations views, approvals and CSV exports share one authorization path."""
import csv
import io
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.templating import Jinja2Templates

from . import reports
from .auth import staff_required, store_list, store_required
from .changes import PUBLIC_FIELDS, current_submission, review
from .db import now, run, transaction, use_role
from .errors import DomainError
from .models import Staff, Store
from .schemas import Change, Decision

pages = APIRouter()
router = APIRouter(prefix="/api/v1")
templates = Jinja2Templates(directory=Path(__file__).resolve().parent / "templates")
Bucket = Literal["day", "hour"]
Kind = Literal["footfall", "revenue", "orders", "refunds", "devices", "visits"]
CSV_FIELDS = {
    "footfall": ["start", "business_date", "in", "out", "observed_in", "observed_out", "adjustment_in",
                 "adjustment_out", "coverage_status", "covered_device_minutes", "expected_device_minutes", "latest_complete_at", "observed_periods"],
    "revenue": ["business_date", "currency", "paid_minor", "refund_minor", "net_minor"],
    "orders": ["pos_order_no", "business_date", "paid_at", "currency", "amount_minor", "refunded_minor", "member_linked"],
    "refunds": ["pos_refund_no", "pos_order_no", "business_date", "refunded_at", "currency", "amount_minor"],
    "devices": ["id", "name", "active", "can_count", "online", "camera_state", "last_seen_at", "last_processed_at",
                "outbox_depth", "clock_skew_seconds", "version"],
    "visits": ["business_date", "visit_count"],
}
StaffSession = Annotated[Staff, Depends(staff_required)]
AuthorizedStore = Annotated[Store, Depends(store_required)]


@pages.get("/", include_in_schema=False)
@pages.get("/dashboard", include_in_schema=False)
def dashboard(request: Request):
    return templates.TemplateResponse(request=request, name="dashboard.html")


def requested_period(start: Annotated[date | None, Query(alias="from")] = None,
                     end: Annotated[date | None, Query(alias="to")] = None):
    return start, end


Period = Annotated[tuple[date | None, date | None], Depends(requested_period)]


@contextmanager
def operations(request, store, staff, dates, bucket="day"):
    with transaction(request.app, "ft_reader", **staff.scope(store)) as db:
        instant = now(db)
        start, end = reports.period(store, staff, instant, *dates, bucket=bucket)
        yield db, start, end, instant


@router.get("/stores/{store_id}/footfall")
def traffic(request: Request, store: AuthorizedStore, staff: StaffSession, dates: Period, bucket: Bucket = "day"):
    with operations(request, store, staff, dates, bucket) as (db, start, end, instant):
        return reports.footfall(db, store, start, end, bucket, instant)


@router.get("/stores/{store_id}/revenue")
def cash(request: Request, store: AuthorizedStore, staff: StaffSession, dates: Period):
    with operations(request, store, staff, dates) as (db, start, end, _):
        return reports.revenue(db, store, start, end)


@router.get("/stores/{store_id}/orders")
def receipts(request: Request, store: AuthorizedStore, staff: StaffSession, dates: Period,
             limit: Annotated[int, Query(ge=1, le=500)] = 100,
             offset: Annotated[int, Query(ge=0, le=100_000)] = 0):
    with operations(request, store, staff, dates) as (db, start, end, _):
        return reports.orders(db, store, start, end, limit, offset)


@router.get("/stores/{store_id}/visits")
def visits(request: Request, store: AuthorizedStore, staff: StaffSession, dates: Period):
    with operations(request, store, staff, dates) as (db, start, end, _):
        return reports.visits(db, store, start, end)


@router.get("/stores/{store_id}/devices")
def device_status(request: Request, store: AuthorizedStore, staff: StaffSession):
    with transaction(request.app, "ft_reader", **staff.scope(store)) as db:
        return reports.devices(db, store, staff, now(db))


def spreadsheet_value(value):
    if isinstance(value, str) and (value[:1] in ("\t", "\r", "\n")
                                   or value.lstrip()[:1] in ("=", "+", "-", "@", "＝", "＋", "－", "＠")):
        return "'" + value
    return value


@router.get("/stores/{store_id}/export.csv")
def export(request: Request, store: AuthorizedStore, staff: StaffSession, dates: Period,
           kind: Kind = "footfall", bucket: Bucket = "day"):
    with operations(request, store, staff, dates, bucket if kind == "footfall" else "day") as (db, start, end, instant):
        if kind == "devices":
            rows = reports.devices(db, store, staff, instant)["rows"]
        elif kind in ("orders", "refunds"):
            tickets = reports.orders(db, store, start, end, 10001)
            rows = tickets["payments" if kind == "orders" else "refunds"]
        elif kind == "footfall":
            traffic = reports.footfall(db, store, start, end, bucket, instant)["rows"]
            rows = [{**row, "in": row["display_in"], "out": row["display_out"],
                     "observed_periods": " / ".join(" to ".join(span) for span in row["observed_periods"])}
                    for row in traffic]
        else:
            query = {"visits": reports.visits, "revenue": reports.revenue}[kind]
            rows = query(db, store, start, end)["rows"]
    if len(rows) > 10000:
        raise DomainError("shorten_export_period", 422)
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=CSV_FIELDS[kind])
    writer.writeheader()
    writer.writerows({key: spreadsheet_value(value) for key, value in row.items() if key in CSV_FIELDS[kind]} for row in rows)
    return Response("\ufeff" + stream.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{kind}-{store.id}.csv"'})


@router.get("/reports/compare")
def compare(request: Request, staff: StaffSession, dates: Period,
            store_id: Annotated[list[UUID] | None, Query(max_length=20)] = None):
    authorized = {store.id: store for store in store_list(request.app, staff)}
    selected = list(dict.fromkeys(store_id)) if store_id else list(authorized)
    if len(selected) > 20:
        raise DomainError("too_many_stores")
    if set(selected) - authorized.keys():
        raise DomainError("store_forbidden", 403)
    result = []
    with transaction(request.app, "ft_reader") as db:
        instant = now(db)
        for key in selected:
            store = authorized[key]
            use_role(db, "ft_reader", **staff.scope(store))
            start, end = reports.period(store, staff, instant, *dates)
            result.append(reports.compare(db, store, start, end, instant))
    return {"rows": result, "as_of": instant}


@router.get("/stores/{store_id}/changes")
def changes(request: Request, store: AuthorizedStore, staff: StaffSession,
            limit: Annotated[int, Query(ge=1, le=100)] = 100,
            offset: Annotated[int, Query(ge=0)] = 0,
            rejected_device: UUID | None = None,
            status: Literal["pending", "approved", "rejected"] | None = None):
    where = "store_id = :store"
    params = {"store": store.id}
    if status:
        where += " AND status = :status"
        params["status"] = status
    if rejected_device:
        where += " AND status = 'rejected' AND submitted_by = :actor AND source_device_id = :device"
        params.update(actor=staff.id, device=rejected_device)
    with transaction(request.app, "ft_reader", consistent=True, **staff.scope(store)) as db:
        counts = run(db, f"""SELECT count(*) AS total, count(*) FILTER (WHERE status='pending') AS pending
            FROM change_requests WHERE {where}""", **params).mappings().one()
        rows = run(db, f"""SELECT {PUBLIC_FIELDS} FROM change_requests WHERE {where}
            ORDER BY (status = 'pending') DESC,
                CASE WHEN status = 'pending' THEN submitted_at END ASC,
                submitted_at DESC, id LIMIT :limit OFFSET :offset""",
            limit=limit, offset=offset, **params).mappings()
        return {**dict(counts), "rows": [dict(row) for row in rows]}


@router.get("/stores/{store_id}/changes/{change_id}")
def get_change(change_id: UUID, request: Request, store: AuthorizedStore, staff: StaffSession):
    with transaction(request.app, "ft_reader", **staff.scope(store)) as db:
        row = run(db, f"SELECT {PUBLIC_FIELDS} FROM change_requests WHERE store_id=:store AND id=:id",
                  store=store.id, id=change_id).mappings().first()
        if row is None:
            raise DomainError("change_not_found", 404)
        return dict(row)


@router.post("/stores/{store_id}/changes", status_code=202)
def request_change(body: Change, request: Request, store: AuthorizedStore, staff: StaffSession):
    with transaction(request.app) as db:
        receipt = current_submission(db, store, staff, body)
    return {"request_id": body.request_id, "receipt": receipt}


@router.post("/stores/{store_id}/changes/{change_id}/decision")
def decide(body: Decision, change_id: UUID, request: Request, store: AuthorizedStore, staff: StaffSession):
    with transaction(request.app) as db:
        status = review(db, store, staff, change_id, body)
    return {"request_id": change_id, "status": status}


@router.get("/audit/member-access")
def member_audit(request: Request, staff: StaffSession, limit: Annotated[int, Query(ge=1, le=500)] = 100):
    if staff.role != "headquarters" or not staff.member_audit:
        raise DomainError("audit_forbidden", 403)
    with transaction(request.app, "ft_reader", **staff.scope()) as db:
        rows = run(db, """SELECT store_id, device_id, staff_id, member_id, action, result, consent_revision, recorded_at
            FROM member_access_audit WHERE chain_id = :chain ORDER BY recorded_at DESC, id DESC LIMIT :limit""",
            chain=staff.chain_id, limit=limit).mappings()
        return {"rows": [dict(row) for row in rows]}
