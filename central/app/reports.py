"""Reports use half-open periods in the store's timezone."""
from collections import defaultdict
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from .db import first, run
from .errors import DomainError


def period(store, staff, instant, start, end, bucket="day"):
    today = store.day(instant)
    start = start or today
    if not 2000 <= start.year <= 2100:
        raise DomainError("invalid_report_period")
    end = end or start + timedelta(days=1)
    days = (end - start).days
    if not 1 <= days <= (7 if bucket == "hour" else 31):
        raise DomainError("invalid_report_period")
    if staff.role == "employee" and (start != today or end != today + timedelta(days=1)):
        raise DomainError("employee_today_only", 403)
    return start, end


def midnight(day, zone):
    return datetime.combine(day, time.min, zone).astimezone(timezone.utc)


def footfall(db, store, start, end, bucket, instant, *, cutoff=None):
    zone = ZoneInfo(store.timezone)
    start_at, end_at = midnight(start, zone), midnight(end, zone)
    if cutoff is not None:
        end_at = min(end_at, cutoff)
    params = {"store": store.id, "start": start_at, "end": end_at, "bucket": bucket, "zone": store.timezone}
    data_end = min(end_at, instant)
    completed_until = data_end.replace(second=0, microsecond=0)
    raw = run(db, """SELECT date_trunc(:bucket, occurred_at, :zone) AS slot,
        count(*) FILTER (WHERE direction = 'in') AS ins, count(*) FILTER (WHERE direction = 'out') AS outs
        FROM footfall_events WHERE store_id = :store AND occurred_at >= :start AND occurred_at < :end GROUP BY slot""",
        **{**params, "end": data_end}).mappings()
    observed = {row["slot"]: (row["ins"], row["outs"]) for row in raw}
    corrections = run(db, """SELECT date_trunc(:bucket, effective_at, :zone) AS slot,
        sum(in_delta) AS ins, sum(out_delta) AS outs FROM footfall_adjustments
        WHERE store_id = :store AND effective_at >= :start AND effective_at < :end GROUP BY slot""",
        **{**params, "end": data_end}).mappings()
    adjusted = {row["slot"]: (row["ins"], row["outs"]) for row in corrections}
    coverage = run(db, """WITH seen AS (
        SELECT device_id, date_trunc('minute', occurred_at, 'UTC') AS minute,
            count(*) FILTER (WHERE direction = 'in') AS ins, count(*) FILTER (WHERE direction = 'out') AS outs
        FROM footfall_events WHERE store_id = :store AND occurred_at >= :start AND occurred_at < :end
        GROUP BY device_id, minute
    ), latest_coverage AS (
        SELECT DISTINCT ON (device_id, minute_start_utc) device_id, minute_start_utc, store_id,
               processed_seconds, expected_in, expected_out
        FROM footfall_coverage_minute
        WHERE store_id = :store AND minute_start_utc >= :start AND minute_start_utc < :end
        ORDER BY device_id, minute_start_utc, revision DESC
    ), matched AS (
        SELECT c.minute_start_utc, NOT coalesce((
                SELECT h.counting FROM counter_history h WHERE h.store_id = c.store_id
                  AND h.device_id = c.device_id AND h.effective_minute <= c.minute_start_utc
                ORDER BY h.effective_minute DESC LIMIT 1), false) AS outside_schedule,
            c.processed_seconds = 60 AND coalesce(s.ins,0) = c.expected_in
            AND coalesce(s.outs,0) = c.expected_out AS complete
        FROM latest_coverage c
        LEFT JOIN seen s ON s.device_id = c.device_id AND s.minute = c.minute_start_utc
        WHERE c.store_id = :store AND c.minute_start_utc >= :start AND c.minute_start_utc < :end
    )
    SELECT date_trunc(:bucket, minute_start_utc, :zone) AS slot, count(*) AS reported,
        count(*) FILTER (WHERE complete) AS complete,
        count(*) FILTER (WHERE outside_schedule) AS extra,
        range_agg(tstzrange(minute_start_utc, minute_start_utc + interval '1 minute', '[)'))
            FILTER (WHERE complete) AS periods,
        max(minute_start_utc + interval '1 minute') FILTER (WHERE complete) AS latest
    FROM matched GROUP BY slot""", **{**params, "end": completed_until}).mappings()
    covered = {row["slot"]: row for row in coverage}
    intervals = run(db, """WITH periods AS (
        SELECT counting, effective_minute AS since,
            coalesce(lead(effective_minute) OVER (PARTITION BY device_id ORDER BY effective_minute), :end) AS until
        FROM counter_history WHERE store_id=:store AND effective_minute < :end
    ) SELECT since, until FROM periods WHERE counting AND until > :start""", **params).all()

    all_slots = []
    slot = start_at
    while slot < end_at:
        local = slot.astimezone(zone)
        until = slot + timedelta(hours=1) if bucket == "hour" else midnight(local.date() + timedelta(days=1), zone)
        def scheduled_minutes(through):
            return sum(max(0, int((min(until, through, stopped) - max(slot, started)).total_seconds() // 60))
                       for started, stopped in intervals)

        want = scheduled_minutes(completed_until)
        raw_in, raw_out = observed.get(slot, (0, 0))
        delta_in, delta_out = adjusted.get(slot, (0, 0))
        measure = covered.get(slot) or {}
        good = measure.get("complete", 0)
        status = "unknown"
        extra = measure.get("extra", 0)
        want += extra
        if want and good == want and not extra:
            status = "complete"
        elif measure.get("reported"):
            status = "partial"
        elif raw_in or raw_out:
            status = "pending"
        all_slots.append({"start": local.isoformat(), "business_date": local.date(), "in": raw_in + delta_in,
                          "out": raw_out + delta_out, "observed_in": raw_in, "observed_out": raw_out,
                          "adjustment_in": delta_in, "adjustment_out": delta_out, "coverage_status": status,
                          "covered_device_minutes": good, "expected_device_minutes": want,
                          "scheduled_device_minutes": scheduled_minutes(end_at) + extra,
                          "latest_complete_at": measure.get("latest"),
                          "observed_periods": [[span.lower.astimezone(zone).isoformat(), span.upper.astimezone(zone).isoformat()]
                                               for span in (measure.get("periods") or [])]})
        all_slots[-1].update(traffic_display(all_slots[-1]))
        slot = until
    return {"store_id": store.id, "bucket": bucket, "as_of": instant, "rows": all_slots,
            "summary": traffic_totals(all_slots)}


def traffic_display(row):
    covered = row["covered_device_minutes"]
    complete = row["coverage_status"] == "complete"
    return {"display_" + key: row[key] if covered and (row[key] or complete) else None
            for key in ("in", "out")}


def traffic_totals(rows):
    fields = ("in", "out", "observed_in", "observed_out", "covered_device_minutes", "expected_device_minutes")
    result = {field: sum(row[field] for row in rows) for field in fields}
    result["scheduled_device_minutes"] = sum(row.get("scheduled_device_minutes", row["expected_device_minutes"]) for row in rows)
    expected = [row for row in rows if row["expected_device_minutes"] or row["coverage_status"] != "unknown"]
    result["coverage_status"] = ("complete" if expected and all(row["coverage_status"] == "complete" for row in expected)
                                 else "partial" if result["covered_device_minutes"] else "unknown")
    result.update(traffic_display(result))
    return result


def revenue(db, store, start, end, *, cutoff=None):
    rows = run(db, """SELECT business_date, currency, sum(paid) AS paid, sum(refund) AS refund FROM (
        SELECT business_date, currency, amount_minor AS paid, 0 AS refund
        FROM orders WHERE store_id = :store AND business_date >= :start AND business_date < :end
          AND paid_at < coalesce(CAST(:cutoff AS timestamptz), 'infinity')
        UNION ALL
        SELECT business_date, currency, 0, amount_minor
        FROM refunds WHERE store_id = :store AND business_date >= :start AND business_date < :end
          AND refunded_at < coalesce(CAST(:cutoff AS timestamptz), 'infinity')
    ) AS cash GROUP BY business_date, currency ORDER BY business_date, currency""",
        store=store.id, start=start, end=end, cutoff=cutoff).mappings()
    totals = defaultdict(lambda: {"paid_minor": 0, "refund_minor": 0, "net_minor": 0})
    days = []
    for row in rows:
        paid, returned = int(row["paid"]), int(row["refund"])
        values = {"paid_minor": paid, "refund_minor": returned, "net_minor": paid - returned}
        currency = row["currency"]
        days.append({"business_date": row["business_date"], "currency": currency, **values})
        for key, value in values.items():
            totals[currency][key] += value
    return {"store_id": store.id, "rows": days,
            "totals": [{"currency": currency, **values} for currency, values in sorted(totals.items())]}


def orders(db, store, start, end, limit, offset=0):
    params = {"store": store.id, "start": start, "end": end, "limit": limit, "offset": offset}
    payments = run(db, """SELECT pos_order_no, business_date, paid_at, currency, amount_minor,
        refunded_minor, member_id IS NOT NULL AS member_linked
        FROM orders WHERE store_id = :store AND business_date >= :start AND business_date < :end
        ORDER BY paid_at DESC, pos_order_no LIMIT :limit OFFSET :offset""", **params).mappings()
    refunds = run(db, """SELECT pos_refund_no, pos_order_no, business_date, refunded_at, currency, amount_minor
        FROM refunds WHERE store_id = :store AND business_date >= :start AND business_date < :end
        ORDER BY refunded_at DESC, pos_refund_no LIMIT :limit OFFSET :offset""", **params).mappings()
    return {"store_id": store.id, "payments": [dict(row) for row in payments],
            "refunds": [dict(row) for row in refunds]}


def visits(db, store, start, end):
    rows = run(db, """SELECT business_date, count(*) AS visit_count FROM member_visits
        WHERE store_id = :store AND business_date >= :start AND business_date < :end
        GROUP BY business_date ORDER BY business_date""", store=store.id, start=start, end=end).mappings()
    return {"store_id": store.id, "rows": [dict(row) for row in rows]}


def devices(db, store, staff, instant):
    rows = run(db, """SELECT d.id, d.name, d.camera_state, d.last_seen_at, d.last_processed_at,
        d.outbox_depth, d.clock_skew_seconds, d.version, k.active, k.can_count
        FROM devices d JOIN device_credentials k ON k.device_id = d.id
        WHERE d.store_id = :store ORDER BY d.name""", store=store.id).mappings()
    result = []
    for row in rows:
        last_seen = row["last_seen_at"]
        today_only = staff.role == "employee"
        old = today_only and (not last_seen or store.day(last_seen) != store.day(instant))
        crossed_day = today_only and row["last_processed_at"] and store.day(row["last_processed_at"]) != store.day(instant)
        connected = row["active"] and last_seen and instant - last_seen <= timedelta(seconds=90)
        result.append({**dict(row), "online": bool(connected), "last_seen_at": None if old else last_seen,
                       "last_processed_at": None if old or crossed_day else row["last_processed_at"],
                       "camera_state": None if old else row["camera_state"],
                       "outbox_depth": None if old else row["outbox_depth"],
                       "version": None if old else row["version"],
                       "clock_skew_seconds": None if old else row["clock_skew_seconds"]})
    return {"store_id": store.id, "rows": result, "as_of": instant}


def compare(db, store, start, end, instant):
    traffic = footfall(db, store, start, end, "day", instant)["rows"]
    count = first(db, """SELECT count(*) AS visits FROM member_visits
        WHERE store_id = :store AND business_date >= :start AND business_date < :end""",
        store=store.id, start=start, end=end)
    totals = traffic_totals(traffic)
    return {"store": store, "observed_periods": [span for row in traffic for span in row["observed_periods"]],
            **totals, "in": totals["display_in"], "out": totals["display_out"],
            "visit_count": count["visits"], "cash": revenue(db, store, start, end)["totals"]}
