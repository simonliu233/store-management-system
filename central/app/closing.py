"""Create append-only 23:59 snapshots and full-period operating reports."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from . import reports
from .db import first, now, run, transaction
from .events import canonical
from .models import Store

GRACE = timedelta(minutes=5)
LAST_MINUTE = timedelta(minutes=1)
MAX_CATCHUP = 7


@dataclass(frozen=True)
class ClosingPeriod:
    cadence: str
    phase: str
    start: date
    end: date
    cutoff: datetime


def month_start(day):
    return day.replace(day=1)


def period_end(start, cadence):
    if cadence == "daily":
        return start + timedelta(days=1)
    return month_start(start + timedelta(days=32))


def due_periods(start_on, last_final, zone, instant):
    day = instant.astimezone(zone).date()
    for cadence, current, first_period in (
        ("daily", day, start_on), ("monthly", month_start(day), month_start(start_on)),
    ):
        end = period_end(current, cadence)
        close = reports.midnight(end, zone)
        if current >= first_period and close - LAST_MINUTE <= instant < close:
            yield ClosingPeriod(cadence, "snapshot", current, end, close - LAST_MINUTE)
        previous = last_final.get(cadence)
        start = max(first_period, period_end(previous, cadence)) if previous else first_period
        for _ in range(MAX_CATCHUP):
            end = period_end(start, cadence)
            close = reports.midnight(end, zone)
            if instant < close + GRACE:
                break
            yield ClosingPeriod(cadence, "final", start, end, close)
            start = end


def available_stores(app):
    with transaction(app) as db:
        return [Store(**row) for row in run(db, "SELECT * FROM stores ORDER BY id").mappings()]


def activity_counts(db, **window):
    row = first(db, """SELECT
        (SELECT count(*) FROM orders WHERE store_id = :store AND business_date >= :start
             AND business_date < :end AND paid_at < :cutoff) AS payment_count,
        (SELECT count(*) FROM refunds WHERE store_id = :store AND business_date >= :start
             AND business_date < :end AND refunded_at < :cutoff) AS refund_count,
        (SELECT count(*) FROM merchandise_returns WHERE store_id = :store AND business_date >= :start
             AND business_date < :end AND received_at < :cutoff) AS return_count,
        (SELECT coalesce(sum(quantity), 0) FROM merchandise_returns WHERE store_id = :store
             AND business_date >= :start AND business_date < :end AND received_at < :cutoff) AS returned_units,
        (SELECT count(DISTINCT staff_id) FROM staff_attendance WHERE store_id = :store
             AND business_date >= :start AND business_date < :end AND checked_in_at < :cutoff) AS staff_count,
        (SELECT count(*) FROM staff_attendance WHERE store_id = :store AND business_date >= :start
             AND business_date < :end AND checked_in_at < :cutoff) AS check_in_count""", **window)
    return dict(row)


def collect_facts(db, store, period, instant):
    start, end, cutoff = period.start, period.end, period.cutoff
    traffic = reports.footfall(db, store, start, end, "day", instant, cutoff=cutoff)["rows"]
    revenue = reports.revenue(db, store, start, end, cutoff=cutoff)
    params = {"store": store.id, "start": start, "end": end, "cutoff": cutoff}
    facts = activity_counts(db, **params)
    facts["traffic"] = reports.traffic_totals(traffic)
    facts["traffic"]["observed_periods"] = [span for row in traffic for span in row["observed_periods"]]
    facts["currency"] = store.currency
    facts["cash"] = revenue["totals"] or [
        {"currency": store.currency, "paid_minor": 0, "refund_minor": 0, "net_minor": 0}
    ]
    if period.cadence == "daily":
        staff = run(db, """SELECT u.username, a.checked_in_at
            FROM staff_attendance a JOIN staff u ON u.id = a.staff_id
            WHERE a.store_id = :store AND a.business_date = :start AND a.checked_in_at < :cutoff
            ORDER BY a.checked_in_at, u.username""", store=store.id, start=start, cutoff=cutoff).mappings()
        facts["staff"] = [{"username": row["username"], "checked_in_at": row["checked_in_at"].isoformat()} for row in staff]
    else:
        amounts = defaultdict(dict)
        for row in revenue["rows"]:
            amounts[row["business_date"]][row["currency"]] = row["net_minor"]
        facts["days"] = [
            {"date": row["business_date"].isoformat(), "in": row["in"], "out": row["out"],
             "display_in": row["display_in"], "display_out": row["display_out"],
             "observed_periods": row["observed_periods"],
             "coverage_status": row["coverage_status"], "expected_device_minutes": row["expected_device_minutes"],
             "covered_device_minutes": row["covered_device_minutes"], "net_minor": amounts[row["business_date"]]}
            for row in traffic
        ]
    return facts


def save_report(db, store, period, instant):
    key = {"store": store.id, "cadence": period.cadence, "phase": period.phase, "start": period.start}
    if first(db, """SELECT id FROM operating_reports
        WHERE store_id = :store AND cadence = :cadence AND period_start = :start AND phase = :phase""", **key):
        return 0
    facts = collect_facts(db, store, period, instant)
    saved = run(db, """INSERT INTO operating_reports (id, store_id, cadence, phase, period_start,
            period_end, cutoff_at, facts)
        VALUES (:id, :store, :cadence, :phase, :start, :end, :cutoff, CAST(:facts AS jsonb))
        ON CONFLICT (store_id, cadence, period_start, phase) DO NOTHING""",
        **key, id=uuid4(), end=period.end, cutoff=period.cutoff, facts=canonical(facts))
    return saved.rowcount


def close_store(app, store, instant=None):
    with transaction(app, "ft_summary_worker", consistent=True, store_id=store.id) as db:
        acquired = run(db, "SELECT pg_try_advisory_xact_lock(hashtextextended(:name, 0))",
                       name=f"facetech:closing:{store.id}").scalar_one()
        if not acquired:
            return 0
        instant = instant or now(db)
        run(db, """INSERT INTO operating_report_start (store_id, starts_on) VALUES (:store, :day)
            ON CONFLICT DO NOTHING""", store=store.id, day=store.day(instant))
        start = run(db, "SELECT starts_on FROM operating_report_start WHERE store_id = :store",
                    store=store.id).scalar_one()
        finals = dict(run(db, """SELECT cadence, max(period_start) FROM operating_reports
            WHERE store_id = :store AND phase = 'final' GROUP BY cadence""",
            store=store.id).all())
        periods = due_periods(start, finals, ZoneInfo(store.timezone), instant)
        return sum(save_report(db, store, period, instant) for period in periods)
