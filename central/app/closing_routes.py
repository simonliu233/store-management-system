"""Store attendance and read-only management summaries."""
from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from .auth import device_required, staff_required, store_required
from . import reports
from .closing import month_start
from .db import first, run, transaction
from .errors import DomainError
from .models import RETAIL_ROLES, Device, Staff, Store

router = APIRouter(prefix="/api/v1/stores/{store_id}")
MANAGEMENT = frozenset({"store_manager", "regional_manager"})
StoreAccess = Annotated[Store, Depends(store_required)]
StaffAccess = Annotated[Staff, Depends(staff_required)]
DeviceAccess = Annotated[Device, Depends(device_required)]

REPORT_FIELDS = "r.id, r.cadence, r.phase, r.period_start, r.period_end, r.cutoff_at, r.generated_at"


def require_role(staff, roles):
    if staff.role not in roles:
        raise DomainError("report_role_forbidden", 403)


@router.get("/closing-reports")
def list_reports(request: Request, store: StoreAccess, staff: StaffAccess,
                 cadence: Literal["daily", "monthly"] = "daily",
                 limit: Annotated[int, Query(ge=1, le=120)] = 60, period: date | None = None):
    require_role(staff, MANAGEMENT)
    if period and cadence == "monthly":
        period = month_start(period)
    with transaction(request.app, "ft_reader", **staff.scope(store)) as db:
        rows = run(db, f"""SELECT {REPORT_FIELDS} FROM operating_reports r
            WHERE r.store_id = :store AND r.cadence = :cadence
              AND (CAST(:period AS date) IS NULL OR r.period_start = :period)
            ORDER BY r.period_start DESC, (r.phase = 'final') DESC LIMIT :limit""",
            store=store.id, cadence=cadence, period=period, limit=limit).mappings()
        return {"rows": [dict(row) for row in rows]}


@router.get("/closing-reports/{report_id}")
def read_report(report_id: UUID, request: Request, store: StoreAccess, staff: StaffAccess):
    require_role(staff, MANAGEMENT)
    with transaction(request.app, "ft_reader", **staff.scope(store)) as db:
        row = first(db, f"""SELECT {REPORT_FIELDS}, r.facts,
            a.analysis, a.model AS analysis_model, a.generated_at AS analysed_at
            FROM operating_reports r LEFT JOIN operating_report_insights a
              ON a.store_id = r.store_id AND a.report_id = r.id
            WHERE r.store_id = :store AND r.id = :report""", store=store.id, report=report_id)
        if not row:
            raise DomainError("closing_report_not_found", 404)
        return dict(row)


@router.get("/closing-reports/{report_id}/reconciliation")
def reconcile(report_id: UUID, request: Request, store: StoreAccess, staff: StaffAccess,
              offset: Annotated[int, Query(ge=0)] = 0):
    require_role(staff, MANAGEMENT)
    with transaction(request.app, "ft_reader", consistent=True, **staff.scope(store)) as db:
        report = first(db, """SELECT period_start, period_end, cutoff_at, facts, cash_snapshot IS NOT NULL AS traced
            FROM operating_reports WHERE store_id=:store AND id=:report""", store=store.id, report=report_id)
        if not report:
            raise DomainError("closing_report_not_found", 404)
        start, end = report["period_start"], report["period_end"]
        cash = reports.revenue(db, store, start, end, cutoff=report["cutoff_at"])["totals"]
        current = {row["currency"]: row["net_minor"] for row in cash}
        sealed = {row["currency"]: row["net_minor"] for row in report["facts"]["cash"]}
        differences = [{"currency": currency, "net_minor": current.get(currency, 0) - sealed.get(currency, 0)}
                       for currency in sorted(current.keys() | sealed.keys())]
        # Compare against the actual repeatable-read snapshot. A concurrent transaction may
        # have started before the report and still have committed after the report was sealed.
        rows = run(db, """WITH report AS (
            SELECT cash_snapshot FROM operating_reports WHERE id=:report AND store_id=:store
        ), late AS (
            SELECT 'payment' AS kind, o.pos_order_no AS receipt, o.pos_order_no, o.paid_at AS at,
                   o.amount_minor, o.currency, o.paid_at, o.amount_minor AS original_minor
            FROM orders o CROSS JOIN report r
            WHERE o.store_id=:store AND o.business_date >= :start AND o.business_date < :end
              AND o.paid_at < :cutoff AND o.booked_xid IS NOT NULL
              AND (r.cash_snapshot IS NULL OR NOT pg_visible_in_snapshot(o.booked_xid, r.cash_snapshot))
            UNION ALL
            SELECT 'refund', f.pos_refund_no, f.pos_order_no, f.refunded_at, -f.amount_minor,
                   f.currency, o.paid_at, o.amount_minor
            FROM refunds f JOIN orders o USING (store_id, pos_order_no) CROSS JOIN report r
            WHERE f.store_id=:store AND f.business_date >= :start AND f.business_date < :end
              AND f.refunded_at < :cutoff AND f.booked_xid IS NOT NULL
              AND (r.cash_snapshot IS NULL OR NOT pg_visible_in_snapshot(f.booked_xid, r.cash_snapshot))
        ) SELECT * FROM late ORDER BY at, kind, receipt LIMIT 51 OFFSET :offset""",
            store=store.id, report=report_id, start=start, end=end, cutoff=report["cutoff_at"], offset=offset).mappings().all()
        counts = first(db, """SELECT
            (SELECT count(*) FROM orders WHERE store_id=:store AND business_date >= :start AND business_date < :end
                AND paid_at < :cutoff) +
            (SELECT count(*) FROM refunds WHERE store_id=:store AND business_date >= :start AND business_date < :end
                AND refunded_at < :cutoff) AS total""", store=store.id, start=start, end=end, cutoff=report["cutoff_at"])
        facts = report["facts"]
        return {"differences": differences,
                "count": counts["total"] - facts["payment_count"] - facts["refund_count"],
                "complete_detail": report["traced"], "rows": [dict(row) for row in rows[:50]], "more": len(rows) > 50}


def check_in_status(db, store, staff):
    row = first(db, """SELECT ft_business_date(:store, now()) AS business_date,
        (SELECT checked_in_at FROM staff_attendance WHERE store_id = :store AND staff_id = :staff
           AND business_date = ft_business_date(:store, now())) AS checked_in_at""",
        store=store.id, staff=staff.id)
    return dict(row)


@router.get("/attendance/me")
def attendance(request: Request, store: StoreAccess, staff: StaffAccess):
    require_role(staff, RETAIL_ROLES)
    with transaction(request.app, "ft_attendance", **staff.scope(store)) as db:
        return check_in_status(db, store, staff)


@router.post("/attendance/me")
def check_in(request: Request, store: StoreAccess, staff: StaffAccess, device: DeviceAccess):
    require_role(staff, RETAIL_ROLES)
    if device.store.id != store.id or not device.can_member:
        raise DomainError("attendance_device_forbidden", 403)
    with transaction(request.app, "ft_attendance", **staff.scope(store), device_id=device.id) as db:
        run(db, """INSERT INTO staff_attendance (store_id, staff_id, device_id, business_date)
            VALUES (:store, :staff, :device, ft_business_date(:store, now()))
            ON CONFLICT (store_id, staff_id, business_date) DO NOTHING""",
            store=store.id, staff=staff.id, device=device.id)
        return check_in_status(db, store, staff)
