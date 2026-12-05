"""Store-local schedule, report permissions, and analysis integration."""
import json
import os
from datetime import date, datetime, timedelta
from threading import Event
from urllib.error import URLError
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError

from central.app import closing_jobs
from central.app.closing import available_stores, close_store, due_periods
from central.app.closing_ai import LocalAnalysis, analyse_next
from central.app.db import now, run, transaction
from central.app.main import create_app
from scripts.seed_demo import identifier

from conftest import api, batch, event
from test_permissions import decide, submit

HK = ZoneInfo("Asia/Hong_Kong")
LATE_DAY = date(2025, 2, 28)


def at(day, seconds):
    return datetime.combine(day, datetime.min.time(), HK) + timedelta(seconds=seconds)


def closing_path(store, report_id=""):
    suffix = "/" + str(report_id) if report_id else ""
    return f"/stores/{store}/closing-reports" + suffix


def closing_store(lab, store_id, start):
    with lab.owner.begin() as db:
        run(db, """INSERT INTO operating_report_start (store_id, starts_on) VALUES (:store, :day)
            ON CONFLICT (store_id) DO UPDATE SET starts_on = excluded.starts_on""", store=store_id, day=start)
    return next(store for store in available_stores(lab.client.app) if str(store.id) == store_id)


def test_scheduler_last_minute_and_month_boundaries():
    finals = {"daily": LATE_DAY - timedelta(days=1)}
    cutoff = at(LATE_DAY, 23 * 3600 + 59 * 60)
    assert list(due_periods(LATE_DAY, finals, HK, cutoff - timedelta(seconds=1))) == []
    planned = list(due_periods(LATE_DAY, finals, HK, cutoff))
    assert [(item.cadence, item.phase, item.start) for item in planned] == [
        ("daily", "snapshot", LATE_DAY), ("monthly", "snapshot", date(2025, 2, 1))]
    assert all(item.cutoff == cutoff for item in planned)
    midnight = at(date(2025, 3, 1), 0)
    assert not list(due_periods(LATE_DAY, finals, HK, midnight + timedelta(minutes=4, seconds=59)))
    assert [item.phase for item in due_periods(LATE_DAY, finals, HK, midnight + timedelta(minutes=5))] == [
        "final", "final"]
    assert not list(due_periods(LATE_DAY, finals, ZoneInfo("America/New_York"), cutoff))
    leap = date(2024, 2, 29)
    month_end = list(due_periods(leap, {}, HK, at(leap, 23 * 3600 + 59 * 60)))[1]
    assert month_end.end == date(2024, 3, 1)


def test_background_task_starts_with_central_service(lab, monkeypatch):
    cutoff = at(LATE_DAY, 23 * 3600 + 59 * 60)
    store = closing_store(lab, lab.other_chain, LATE_DAY)
    original = closing_jobs.close_due
    done = Event()

    def use_test_clock(app):
        original(app, cutoff)
        done.set()

    monkeypatch.setenv("FT_LOCAL_AI_MODEL", "")
    monkeypatch.setattr(closing_jobs, "available_stores", lambda _: [store])
    monkeypatch.setattr(closing_jobs, "close_due", use_test_clock)
    app = create_app(engine=lab.engine, local_http=True, hosts=["testserver"], schedule_reports=True)
    with TestClient(app) as client:
        assert client.get("/readyz").status_code == 200
        assert done.wait(3)
        with transaction(app, "ft_summary_worker", store_id=store.id) as db:
            assert run(db, "SELECT count(*) FROM operating_reports WHERE phase = 'snapshot'").scalar_one() == 2


def test_check_in_uses_current_employee_and_registered_store_device(lab):
    path = f"/stores/{lab.mk}/attendance/me"
    status = api(lab, "GET", path, "mk-employee").json()
    assert status["checked_in_at"] is None
    assert api(lab, "POST", path, "mk-employee").status_code == 401
    assert api(lab, "POST", path, "mk-employee", "st-01").status_code == 403
    assert api(lab, "POST", path, "regional-manager", "mk-01").status_code == 403
    assert api(lab, "POST", path, "headquarters", "mk-01").status_code == 403
    result = api(lab, "POST", path, "mk-employee", "mk-01")
    assert result.status_code == 200, result.text
    saved = result.json()
    assert saved["checked_in_at"] and saved["business_date"] == status["business_date"]
    assert api(lab, "POST", path, "mk-employee", "mk-01").json() == saved
    assert api(lab, "GET", path, "mk-manager").json()["checked_in_at"] is None
    assert api(lab, "GET", path, "st-employee").status_code == 403


def test_employee_return_requires_their_manager_and_preserves_the_cash_total(lab):
    with transaction(lab.client.app) as db:
        instant = now(db)
    order = "EMPLOYEE-RETURN-" + uuid4().hex
    purchase_at = instant - timedelta(days=1)
    assert batch(lab, "mk-pos-01", event("pos.order_paid", purchase_at, pos_order_no=order,
                                        amount_minor=9500, currency="HKD"))[0]["status"] == "accepted"
    fields = {"pos_order_no": order, "pos_return_no": order + "-return", "quantity": 3}
    before = api(lab, "GET", f"/stores/{lab.mk}/revenue", "mk-manager").json()["totals"]
    reply, _ = submit(lab, lab.mk, "mk-employee", kind="pos.return_recorded",
                      when=instant - timedelta(days=1), **fields)
    assert reply.status_code == 403
    reply, request_id = submit(lab, lab.mk, "mk-employee", kind="pos.return_recorded", when=instant, **fields)
    assert reply.status_code == 202, reply.text

    def returns():
        with transaction(lab.client.app, "ft_summary_worker", store_id=lab.mk) as db:
            return run(db, "SELECT business_date, quantity FROM merchandise_returns WHERE store_id = :store",
                       store=lab.mk).all()

    assert returns() == []
    assert decide(lab, lab.mk, "regional-manager", request_id).status_code == 403
    assert decide(lab, lab.mk, "st-manager", request_id).status_code == 403
    assert decide(lab, lab.mk, "mk-manager", request_id).status_code == 200
    assert decide(lab, lab.mk, "mk-manager", request_id).status_code == 200
    assert returns() == [(instant.astimezone(HK).date(), 3)]
    assert api(lab, "GET", f"/stores/{lab.mk}/revenue", "mk-manager").json()["totals"] == before


def test_sealed_daily_and_monthly_reports_use_cutoff_and_management_scope(lab):
    application = lab.client.app
    mk = closing_store(lab, lab.mk, LATE_DAY)
    st = closing_store(lab, lab.st, LATE_DAY)
    day = LATE_DAY
    cutoff = at(day, 23 * 3600 + 59 * 60)
    paid_time = at(day, 10 * 3600)
    order = "CLOSING-" + uuid4().hex
    statuses = batch(lab, "mk-pos-01",
        event("pos.order_paid", paid_time, pos_order_no=order, amount_minor=12000, currency="HKD"),
        event("pos.refund_issued", at(day, 12 * 3600), pos_order_no=order,
              pos_refund_no=order + "-refund", amount_minor=2000, currency="HKD"),
        event("pos.order_paid", cutoff + timedelta(seconds=10), pos_order_no=order + "-late",
              amount_minor=5000, currency="HKD"))
    assert [result["status"] for result in statuses] == ["accepted"] * 3
    assert all(result["status"] == "accepted" for result in batch(lab, "mk-01",
        event("footfall.crossed", paid_time, direction="in", counter_revision=1),
        event("footfall.crossed", cutoff + timedelta(seconds=10), direction="out", counter_revision=1)))
    accepted, request_id = submit(
        lab, lab.mk, "mk-manager", kind="pos.return_recorded", when=at(day, 14 * 3600),
        pos_order_no=order, pos_return_no=order + "-return", quantity=2)
    assert accepted.status_code == 202, accepted.text
    assert decide(lab, lab.mk, "mk-manager", request_id).status_code == 403
    assert decide(lab, lab.mk, "regional-manager", request_id).status_code == 200
    assert decide(lab, lab.mk, "regional-manager", request_id).status_code == 200
    with lab.owner.begin() as db:
        for actor, device, timestamp in (
            ("mk-employee", "mk-01", at(day, 8 * 3600)),
            ("mk-manager", "mk-01", cutoff + timedelta(seconds=15)),
            ("st-employee", "st-01", at(day, 9 * 3600)),
        ):
            store_id = lab.mk if actor.startswith("mk") else lab.st
            run(db, """INSERT INTO staff_attendance
                (store_id, staff_id, device_id, business_date, checked_in_at)
                VALUES (:store, :staff, :device, :day, :at)""",
                store=store_id, staff=identifier("staff:" + actor),
                device=identifier("device:" + device), day=day, at=timestamp)

    assert close_store(application, mk, cutoff - timedelta(seconds=1)) == 0
    assert close_store(application, mk, cutoff) == 2
    assert close_store(application, mk, cutoff + timedelta(seconds=3)) == 0
    daily = api(lab, "GET", closing_path(lab.mk), "mk-manager").json()["rows"]
    assert len(daily) == 1
    snapshot = api(lab, "GET", closing_path(lab.mk, daily[0]["id"]), "regional-manager").json()
    assert snapshot["phase"] == "snapshot"
    assert snapshot["facts"]["cash"][0] == {
        "currency": "HKD", "paid_minor": 12000, "refund_minor": 2000, "net_minor": 10000}
    assert (snapshot["facts"]["traffic"]["in"], snapshot["facts"]["traffic"]["out"]) == (1, 0)
    assert (snapshot["facts"]["refund_count"], snapshot["facts"]["returned_units"]) == (1, 2)
    assert [person["username"] for person in snapshot["facts"]["staff"]] == ["mk-employee"]

    final_at = cutoff + timedelta(minutes=6)
    assert close_store(application, mk, final_at) == 2
    assert close_store(application, st, final_at) == 2
    assert close_store(application, mk, final_at) == 0
    reports = api(lab, "GET", closing_path(lab.mk), "mk-manager").json()["rows"]
    assert [report["phase"] for report in reports] == ["final", "snapshot"]
    dated = api(lab, "GET", closing_path(lab.mk), "mk-manager", params={"period": day.isoformat()})
    assert dated.json()["rows"] == reports
    assert api(lab, "GET", closing_path(lab.mk), "mk-manager",
               params={"period": "2025-02-27"}).json()["rows"] == []
    final = api(lab, "GET", closing_path(lab.mk, reports[0]["id"]), "mk-manager").json()
    assert final["facts"]["cash"][0]["net_minor"] == 15000
    assert final["facts"]["traffic"]["out"] == 1
    assert [person["username"] for person in final["facts"]["staff"]] == ["mk-employee", "mk-manager"]
    assert api(lab, "GET", closing_path(lab.mk, daily[0]["id"]), "mk-manager").json() == snapshot

    path = closing_path(lab.mk, reports[0]["id"]) + "/reconciliation"
    late_no = order + "-supplement"
    assert batch(lab, "mk-pos-01", event("pos.order_paid", paid_time, pos_order_no=late_no,
                                         amount_minor=8000, currency="HKD"))[0]["status"] == "accepted"
    reconciled = api(lab, "GET", path, "mk-manager").json()
    assert reconciled["complete_detail"] and reconciled["count"] == 1
    assert reconciled["differences"] == [{"currency": "HKD", "net_minor": 8000}]
    assert [row["receipt"] for row in reconciled["rows"]] == [late_no]
    refund_no = order + "-post-close"
    refund = event("pos.refund_issued", paid_time + timedelta(seconds=30), pos_order_no=order,
                   pos_refund_no=refund_no, amount_minor=2500, currency="HKD")
    assert batch(lab, "mk-pos-01", refund)[0]["status"] == "accepted"
    updated = api(lab, "GET", path, "mk-manager").json()
    assert updated["count"] == 2 and updated["differences"] == [{"currency": "HKD", "net_minor": 5500}]
    assert [(r["receipt"], r["amount_minor"]) for r in updated["rows"]] == [(late_no, 8000), (refund_no, -2500)]
    assert updated["rows"][1]["pos_order_no"] == order
    assert api(lab, "GET", closing_path(lab.mk, reports[0]["id"]), "mk-manager").json() == final
    assert api(lab, "GET", path, "st-manager").status_code == 403

    monthly = api(lab, "GET", closing_path(lab.mk), "mk-manager", params={"cadence": "monthly"}).json()["rows"]
    assert len(monthly) == 2
    dated_month = api(lab, "GET", closing_path(lab.mk), "mk-manager",
                      params={"cadence": "monthly", "period": day.isoformat()})
    assert dated_month.json()["rows"] == monthly
    full_month = api(lab, "GET", closing_path(lab.mk, monthly[0]["id"]), "mk-manager").json()
    assert full_month["period_start"] == "2025-02-01" and "staff" not in full_month["facts"]
    assert full_month["facts"]["cash"][0]["net_minor"] == 15000 and full_month["analysis"] is None

    for other in ("mk-employee", "headquarters", "st-manager"):
        assert api(lab, "GET", closing_path(lab.mk), other).status_code == 403
        assert api(lab, "GET", closing_path(lab.mk, reports[0]["id"]), other).status_code == 403
    assert api(lab, "GET", closing_path(lab.st, reports[0]["id"]), "st-manager").status_code == 404
    assert api(lab, "GET", closing_path(lab.st), "regional-manager").status_code == 200
    assert api(lab, "GET", closing_path(lab.other_region), "regional-manager").status_code == 403
    assert api(lab, "PATCH", closing_path(lab.mk, reports[0]["id"]), "mk-manager", json={}).status_code == 405

    with transaction(application, "ft_reader", store_id=lab.mk,
                     staff_id=identifier("staff:mk-employee")) as db:
        assert run(db, "SELECT count(*) FROM operating_reports").scalar_one() == 0
    for role in ("ft_reader", "ft_summary_worker"):
        with pytest.raises(DBAPIError):
            with transaction(application, role, store_id=lab.mk,
                             staff_id=identifier("staff:mk-manager")) as db:
                run(db, "UPDATE operating_reports SET facts = '{}'::jsonb WHERE id = :id", id=reports[0]["id"])


def test_monthly_analysis_payload_excludes_identifiers_and_retries(lab):
    application = lab.client.app
    # This date is independent of the fixed February facts above.
    day = date(2025, 3, 31)
    store = closing_store(lab, lab.mk, day)
    with lab.owner.begin() as db:
        run(db, "INSERT INTO operating_report_insights (report_id, store_id, model, analysis) "
                "SELECT id, store_id, 'fixture', '{}'::jsonb FROM operating_reports WHERE cadence = 'monthly' "
                "ON CONFLICT DO NOTHING")
    assert close_store(application, store, at(day, 23 * 3600 + 59 * 60)) >= 2
    month = api(lab, "GET", closing_path(lab.mk), "mk-manager", params={"cadence": "monthly"}).json()["rows"][0]

    class ModelEndpoint:
        def __init__(self):
            self.calls = 0
            self.fails = True

        def open(self, request, timeout):
            import io
            self.calls += 1
            if self.fails:
                raise URLError("temporary")
            sent = json.loads(request.data)
            context = json.loads(sent["messages"][1]["content"])
            assert "staff" not in context["figures"] and str(store.id) not in request.data.decode()
            assert "days" not in context["figures"] and "staff_count" in context["figures"]
            ranking = {"priorities": ["returns", "traffic", "returns"]}
            payload = {"choices": [{"message": {"content": json.dumps(ranking)}}]}
            return io.BytesIO(json.dumps(payload).encode())

    model = LocalAnalysis("http://127.0.0.1:11434", "unit-model")
    endpoint = ModelEndpoint()
    model.http = endpoint
    assert not analyse_next(application, model)
    with lab.owner.begin() as db:
        assert run(db, "SELECT attempts FROM operating_analysis_retry WHERE report_id = :id",
                   id=UUID(month["id"])).scalar_one() == 1
        run(db, "UPDATE operating_analysis_retry SET retry_after = now() - interval '1 second' "
                "WHERE report_id = :id", id=UUID(month["id"]))
    endpoint.fails = False
    assert analyse_next(application, model)
    assert endpoint.calls == 2
    result = api(lab, "GET", closing_path(lab.mk, month["id"]), "mk-manager").json()
    assert result["analysis_model"] == "unit-model"
    analysis = result["analysis"]
    assert analysis["summary"] == "本期優先檢視退款與退貨、人流與鏡頭覆蓋。"
    assert analysis["observations"][0] == "錄得 0 張退款單、0 張退貨單，人工申報退貨 0 件。"
    assert len(analysis["observations"]) == 4 and len(analysis["actions"]) == 2
    with pytest.raises(ValueError):
        LocalAnalysis("https://example.org", "external")


@pytest.mark.skipif(os.getenv("FT_TEST_LOCAL_AI") != "1", reason="requires the local inference server")
def test_real_local_monthly_analysis(lab):
    application = lab.client.app
    day = date(2024, 11, 30)
    store = closing_store(lab, lab.mk, day)
    cutoff = at(day, 23 * 3600 + 59 * 60)
    order = "AI-" + uuid4().hex
    assert batch(lab, "mk-pos-01", event("pos.order_paid", cutoff - timedelta(hours=4),
                 pos_order_no=order, amount_minor=27500, currency="HKD"))[0]["status"] == "accepted"
    assert close_store(application, store, cutoff) >= 2
    month = next(row for row in api(lab, "GET", closing_path(lab.mk), "mk-manager",
                                   params={"cadence": "monthly"}).json()["rows"]
                 if row["period_start"] == "2024-11-01")
    with lab.owner.begin() as db:
        run(db, """INSERT INTO operating_report_insights (report_id, store_id, model, analysis)
            SELECT id, store_id, 'fixture', '{}'::jsonb FROM operating_reports
            WHERE cadence = 'monthly' AND id <> :target ON CONFLICT DO NOTHING""",
            target=UUID(month["id"]))
    assert analyse_next(application, LocalAnalysis.from_env())
    result = api(lab, "GET", closing_path(lab.mk, month["id"]), "regional-manager").json()
    analysis = result["analysis"]
    assert analysis["summary"] and len(analysis["observations"]) == 4 and len(analysis["actions"]) == 2
    assert any("2024-11-30" in line and "1 張付款小票" in line for line in analysis["observations"])
    assert any("有效鏡頭覆蓋 0.0%" in line for line in analysis["observations"])
    assert result["facts"]["cash"][0]["net_minor"] == 27500
