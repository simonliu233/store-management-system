from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4
from zoneinfo import ZoneInfo

from central.app.db import run

from conftest import api, batch, event
from test_permissions import decide, report, submit

HK = ZoneInfo("Asia/Hong_Kong")
MODEL = "dlib-128-v1"


def utc():
    return datetime.now(timezone.utc)


def confirm(lab, role, device, code, candidate=None, request_id=None):
    fields = {"member_code": code, "check_request_id": request_id or str(uuid4())}
    if candidate:
        fields["candidate_token"] = candidate
    response = api(lab, "POST", "/member-checks", role, device, json=fields)
    assert response.status_code == 200, response.text
    return response.json()


def summary(lab, role, device, check):
    return api(lab, "GET", "/member-checks/" + check["member_check_id"] + "/summary", role, device)


def enroll(lab, member, value):
    path = "/members/" + member["id"] + "/face-template"
    return api(lab, "PUT", path, "mk-employee", "mk-01", json={
        "member_code": member["code"], "consent_given": True, "consent_version": "1",
        "model_version": MODEL, "embedding": [value] * 128,
    })


def new_member(lab, display="共同名稱"):
    result = api(lab, "POST", "/members", "mk-employee", "mk-01", json={
        "member_no": "M-" + uuid4().hex[:10], "display_name": display, "phone_last4": "1234"})
    assert result.status_code == 201, result.text
    row = result.json()
    return {"id": row["member_id"], "code": row["member_code"], "no": row["member_no"]}


def match(lab, value):
    return api(lab, "POST", "/member-recognition/matches", "st-employee", "st-01",
               json={"model_version": MODEL, "embedding": [value] * 128})


def test_midnight_replay_coverage_and_device_state(lab):
    at = (utc() - timedelta(days=12)).replace(hour=15, minute=59, second=25, microsecond=0)
    day = at.astimezone(HK).date()
    next_day = day + timedelta(days=1)
    cross = event("footfall.crossed", at, direction="in", counter_revision=2)
    stamp = at.replace(second=0)
    covered = event("footfall.coverage_minute", stamp + timedelta(minutes=1), minute_start_utc=stamp.isoformat(),
                    processed_seconds=60, expected_in=1, expected_out=0)
    assert batch(lab, "mk-01", covered)[0]["status"] == "accepted"
    period = {"from": str(day)}
    before = report(lab, lab.mk, "mk-manager", **period).json()["rows"][0]
    assert (before["in"], before["covered_device_minutes"]) == (0, 0)
    assert [batch(lab, "mk-01", cross)[0]["status"] for _ in range(3)] == ["accepted", "duplicate", "duplicate"]
    assert batch(lab, "mk-01", {**cross, "payload": {"direction": "out", "counter_revision": 2}})[0] == {
        "event_id": cross["event_id"], "status": "rejected", "reason_code": "content_conflict"}
    after = report(lab, lab.mk, "mk-manager", **period).json()["rows"][0]
    assert (after["in"], after["covered_device_minutes"]) == (1, 1)
    assert report(lab, lab.mk, "mk-manager", **{"from": str(next_day)}).json()["rows"][0]["in"] == 0

    hour = stamp - timedelta(hours=2, minutes=59)
    minutes = [hour + timedelta(minutes=i) for i in range(60)]
    coverage = [event("footfall.coverage_minute", minute + timedelta(minutes=1),
                      minute_start_utc=minute.isoformat(), processed_seconds=60, expected_in=0, expected_out=0)
                for minute in minutes]
    assert all(row["status"] == "accepted" for row in batch(lab, "mk-01", *coverage))
    reply = report(lab, lab.mk, "mk-manager", **period, bucket="hour")
    slot = next(row for row in reply.json()["rows"] if row["start"] == hour.astimezone(HK).isoformat())
    assert (slot["coverage_status"], slot["in"], slot["out"]) == ("complete", 0, 0)

    heartbeat = lab.client.post("/api/v1/devices/heartbeat", headers=lab.devices["mk-01"],
                                json={"camera_state": "paused", "outbox_depth": 4, "version": "test",
                                      "sent_at": (utc() - timedelta(seconds=150)).isoformat()})
    assert heartbeat.status_code == 200
    rows = report(lab, lab.mk, "mk-manager", "devices").json()["rows"]
    camera = next(row for row in rows if row["can_count"])
    assert camera["online"] and camera["camera_state"] == "paused" and camera["outbox_depth"] == 4
    assert -152 < camera["clock_skew_seconds"] < -148


def test_cross_store_face_binding_ambiguity_and_revocation(lab):
    member = new_member(lab)
    assert enroll(lab, member, 0.25).status_code == 200
    candidate = match(lab, 0.25)
    assert candidate.status_code == 200, candidate.text
    candidate = candidate.json()
    assert candidate["status"] == "candidate" and "member_id" not in candidate
    request_id = str(uuid4())
    check = confirm(lab, "st-employee", "st-01", member["code"], candidate["candidate_token"], request_id)
    assert check["member_id"] == member["id"]
    assert confirm(lab, "st-employee", "st-01", member["code"], candidate["candidate_token"], request_id) == check
    assert summary(lab, "st-manager", "st-01", check).status_code == 403
    assert summary(lab, "mk-employee", "mk-01", check).status_code == 403
    assert summary(lab, "st-employee", "mk-01", check).status_code == 403
    device_only = lab.client.get("/api/v1/member-checks/" + check["member_check_id"] + "/summary",
                                 headers=lab.devices["st-01"])
    assert device_only.status_code == 401
    another_session = lab.client.post("/api/v1/auth/login", json={
        "username": "st-employee", "password": lab.passwords["st-employee"]})
    assert another_session.status_code == 200
    token = another_session.json()["access_token"]
    separate = lab.client.get("/api/v1/member-checks/" + check["member_check_id"] + "/summary",
                              headers={**lab.devices["st-01"], "Authorization": "Bearer " + token})
    assert separate.status_code == 403
    with lab.owner.begin() as db:
        assert run(db, "SELECT octet_length(ciphertext) FROM face_templates WHERE member_id = :id",
                   id=member["id"]).scalar_one() == 1052
    valid = summary(lab, "st-employee", "st-01", check)
    assert valid.status_code == 200 and valid.headers["cache-control"] == "no-store"
    assert set(valid.json()) == {"display_name", "member_no", "phone_masked", "purchase_count", "net_spend", "updated_at"}
    assert valid.json()["member_no"] == member["no"]

    another = new_member(lab)
    assert enroll(lab, another, 0.25).status_code == 200
    assert match(lab, 0.25).json() == {"status": "use_member_code"}
    for entry in (member, another):
        revoked = api(lab, "DELETE", "/members/" + entry["id"] + "/face-template", "mk-employee", "mk-01",
                      json={"member_code": entry["code"]})
        assert revoked.status_code == 200, revoked.text
    assert match(lab, 0.25).json() == {"status": "use_member_code"}
    assert summary(lab, "st-employee", "st-01", check).status_code == 403
    assert confirm(lab, "st-employee", "st-01", member["code"])["member_id"] == member["id"]
    assert api(lab, "GET", "/audit/member-access", "regional-manager").status_code == 403
    assert api(lab, "GET", "/audit/member-access", "headquarters").json()["rows"]


def test_concurrent_cash_movement_and_member_totals(lab):
    member = new_member(lab, "跨店消費測試")
    mk = confirm(lab, "mk-employee", "mk-pos-01", member["code"])
    st = confirm(lab, "st-employee", "st-pos-01", member["code"])
    mk_order, st_order = "MK-" + uuid4().hex, "ST-" + uuid4().hex
    payment_mk = event("pos.order_paid", pos_order_no=mk_order, amount_minor=12000, currency="HKD",
                       member_check_id=mk["member_check_id"])
    payment_st = event("pos.order_paid", pos_order_no=st_order, amount_minor=8000, currency="HKD",
                       member_check_id=st["member_check_id"])
    with ThreadPoolExecutor(2) as pool:
        replies = [pool.submit(batch, lab, name, payment) for name, payment in
                   [("mk-pos-01", payment_mk), ("st-pos-01", payment_st)]]
        assert [job.result()[0]["status"] for job in replies] == ["accepted", "accepted"]
    for role, name, check in [("mk-employee", "mk-pos-01", mk), ("st-employee", "st-pos-01", st)]:
        data = summary(lab, role, name, check).json()
        assert data["purchase_count"] == 2
        assert data["net_spend"] == [{"currency": "HKD", "amount_minor": 20000}]
    assert batch(lab, "mk-pos-01", payment_mk)[0]["status"] == "duplicate"
    assert batch(lab, "mk-pos-01", {**payment_mk, "event_id": str(uuid4())})[0]["status"] == "duplicate"
    assert batch(lab, "mk-01", payment_mk)[0]["reason_code"] == "event_capability_forbidden"

    for device, check in [("mk-pos-01", mk), ("st-pos-01", st)]:
        results = batch(lab, device, event("member.visit_confirmed", member_check_id=check["member_check_id"]),
                        event("member.visit_confirmed", member_check_id=check["member_check_id"]))
        assert [row["status"] for row in results] == ["accepted", "duplicate"]

    mk_refund = event("pos.refund_issued", pos_order_no=mk_order, pos_refund_no="R-" + uuid4().hex,
                      amount_minor=2000, currency="HKD")
    st_refund = event("pos.refund_issued", pos_order_no=st_order, pos_refund_no="R-" + uuid4().hex,
                      amount_minor=8000, currency="HKD")
    assert batch(lab, "mk-pos-01", mk_refund)[0]["status"] == "accepted"
    assert batch(lab, "st-pos-01", st_refund)[0]["status"] == "accepted"
    assert batch(lab, "st-pos-01", {**st_refund, "event_id": str(uuid4())})[0]["status"] == "duplicate"
    result = summary(lab, "st-employee", "st-pos-01", st).json()
    assert result["purchase_count"] == 1
    assert result["net_spend"] == [{"currency": "HKD", "amount_minor": 10000}]

    order_no = "RACE-" + uuid4().hex
    before = utc() - timedelta(minutes=2)
    payment = event("pos.order_paid", before, pos_order_no=order_no, amount_minor=10000, currency="HKD")
    refunds = [event("pos.refund_issued", pos_order_no=order_no, pos_refund_no="R-" + uuid4().hex,
                     amount_minor=8000, currency="HKD") for _ in range(2)]
    assert batch(lab, "mk-pos-01", refunds[0])[0]["status"] == "retry"
    assert batch(lab, "mk-pos-01", payment)[0]["status"] == "accepted"
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda refund: batch(lab, "mk-pos-01", refund)[0], refunds))
    assert sorted(row["status"] for row in results) == ["accepted", "rejected"]
    assert next(row for row in results if row["status"] == "rejected")["reason_code"] == "refund_exceeds_balance"
    date = before.astimezone(HK).date().isoformat()
    orders = report(lab, lab.mk, "mk-manager", "orders", **{"from": date}).json()["payments"]
    assert next(row for row in orders if row["pos_order_no"] == order_no)["refunded_minor"] == 8000


def test_device_work_grant_and_approved_only_pos(lab):
    role, device = "mk-employee", "mk-01"
    grant = api(lab, "POST", "/devices/work-grant", role, device).json()
    when = utc()
    order = "MANUAL-" + uuid4().hex
    change_id = str(uuid4())
    payment = {"pos_order_no": order, "currency": "HKD", "amount_minor": 4000}
    queued = event("ops.change_requested", when, grant_id=grant["grant_id"],
                   change={"request_id": change_id, "kind": "pos.order_paid",
                           "payload": payment, "effective_at": when.isoformat(), "reason": "示範付款"})
    assert batch(lab, "st-01", queued)[0]["reason_code"] == "work_grant_invalid"
    assert batch(lab, "mk-01", queued)[0]["status"] == "accepted"
    assert batch(lab, "mk-01", queued)[0]["status"] == "duplicate"

    def tickets():
        return {row["pos_order_no"] for row in report(lab, lab.mk, "mk-employee", "orders").json()["payments"]}

    assert order not in tickets()
    assert decide(lab, lab.mk, "mk-manager", change_id).status_code == 200
    assert order in tickets()

    refund_no = "MANUAL-RETURN-" + uuid4().hex
    response, refund_id = submit(lab, lab.mk, role, kind="pos.refund_issued", pos_order_no=order,
                                 pos_refund_no=refund_no, currency="HKD", amount_minor=500)
    assert response.status_code == 202
    assert decide(lab, lab.mk, "mk-manager", refund_id).status_code == 200
    refunds = report(lab, lab.mk, role, "orders").json()["refunds"]
    assert next(refund for refund in refunds if refund["pos_refund_no"] == refund_no)["amount_minor"] == 500

    previous = utc() - timedelta(days=2)
    other_order = "OLD-" + uuid4().hex
    assert batch(lab, "mk-pos-01", event("pos.order_paid", previous, currency="HKD", amount_minor=1000,
                                         pos_order_no=other_order))[0]["status"] == "accepted"
    response, request_id = submit(lab, lab.mk, role, kind="pos.refund_issued", pos_order_no=other_order,
                                  pos_refund_no="RETURN-" + uuid4().hex, currency="HKD", amount_minor=500)
    assert response.status_code == 202
    denied = decide(lab, lab.mk, "mk-manager", request_id)
    assert (denied.status_code, denied.json()["error"]) == (403, "refund_target_forbidden")
    rows = report(lab, lab.mk, "mk-manager", "changes").json()["rows"]
    assert next(row for row in rows if row["id"] == request_id)["status"] == "pending"


def test_scoped_member_code_retry_and_manager_reissue(lab):
    fields = {"request_id": str(uuid4()), "display_name": "Retry", "member_no": uuid4().hex, "phone_last4": "7621"}
    def issue(role, device, path, data):
        return api(lab, "POST", "/members" + path, role, device, json=data)
    initial = issue("mk-employee", "mk-01", "", fields)
    assert initial.status_code == 201
    assert issue("mk-employee", "mk-01", "", fields).json() == initial.json()
    assert issue("st-employee", "st-01", "", fields).status_code == 409
    assert issue("mk-employee", "mk-01", "", {**fields, "member_no": uuid4().hex}).status_code == 409
    verified = {**fields, "request_id": str(uuid4()), "identity_verified": True}
    def replace(data=verified, role="mk-manager", device="mk-01"):
        return issue(role, device, "/reissue-code", data)
    assert replace(role="mk-employee").status_code == 403
    assert replace(device="st-01").status_code == 403
    assert replace({**verified, "identity_verified": False}).status_code == 422
    assert replace({**verified, "phone_last4": "0000"}).status_code == 409
    updated = replace()
    assert updated.status_code == 200, updated.text
    assert replace().json() == updated.json()
    assert updated.json()["member_code"] != initial.json()["member_code"]
    check = {"member_code": initial.json()["member_code"], "check_request_id": str(uuid4())}
    assert api(lab, "POST", "/member-checks", "mk-employee", "mk-01", json=check).status_code == 403
    confirm(lab, "mk-employee", "mk-01", updated.json()["member_code"])
    assert issue("mk-employee", "mk-01", "", fields).status_code == 409
    assert replace({**verified, "request_id": str(uuid4())}).status_code == 200
    assert replace().status_code == 409
    with lab.owner.begin() as db:
        assert run(db, """SELECT count(*) FROM member_access_audit WHERE member_id=:id
            AND action='reissue_code' AND result='ok'""", id=initial.json()["member_id"]).scalar_one() == 2


def test_elapsed_coverage_and_out_of_order_revisions(lab):
    from central.app import reports
    from central.app.closing import available_stores
    from central.app.db import transaction
    from scripts.seed_demo import identifier

    store = next(s for s in available_stores(lab.client.app) if str(s.id) == lab.mk)
    start = (utc().astimezone(HK) - timedelta(days=39)).replace(hour=0, minute=0, second=0, microsecond=0)
    def seal(at, seconds, revision):
        return event("footfall.coverage_minute", at + timedelta(minutes=1), minute_start_utc=at.isoformat(),
                     processed_seconds=seconds, expected_in=0, expected_out=0, revision=revision)
    newer = seal(start, 60, 2)
    records = [newer, seal(start, 59, 1), newer, *[seal(start + timedelta(minutes=i), 60, 1) for i in range(1, 60)]]
    outcomes = batch(lab, "mk-01", *records)
    assert [r["status"] for r in outcomes] == ["accepted", "accepted", "duplicate"] + ["accepted"] * 59
    for first_minute in range(60, 720, 100):
        remaining = [seal(start + timedelta(minutes=i), 60, 1) for i in range(first_minute, min(720, first_minute + 100))]
        assert all(row["status"] == "accepted" for row in batch(lab, "mk-01", *remaining))
    with transaction(lab.client.app, "ft_reader", store_id=store.id, staff_id=identifier("staff:mk-manager")) as db:
        for elapsed in (60, 720):
            instant = start + timedelta(minutes=elapsed, seconds=30)
            for bucket in ("day", "hour"):
                summary = reports.footfall(db, store, start.date(), start.date() + timedelta(days=1), bucket, instant)["summary"]
                assert (summary["expected_device_minutes"], summary["covered_device_minutes"]) == (elapsed, elapsed)
                assert summary["scheduled_device_minutes"] == 1440
                assert summary["coverage_status"] == "complete" and summary["display_in"] == 0


def test_refund_precision_at_submission(lab):
    paid_at = (utc() - timedelta(minutes=2)).replace(second=37, microsecond=0)
    number = uuid4().hex
    assert batch(lab, "mk-pos-01", event("pos.order_paid", paid_at, pos_order_no=number, amount_minor=5000,
                                         currency="HKD"))[0]["status"] == "accepted"
    fields = {"pos_order_no": number, "pos_refund_no": number + "-r", "amount_minor": 500, "currency": "HKD"}
    failed, bad_id = submit(lab, lab.mk, "mk-manager", kind="pos.refund_issued", when=paid_at.replace(second=0), **fields)
    assert failed.json()["error"] == "refund_before_payment"
    assert api(lab, "GET", f"/stores/{lab.mk}/changes/{bad_id}", "mk-manager").status_code == 404
    for at in (paid_at + timedelta(seconds=1), None):
        fields["pos_refund_no"] = uuid4().hex
        reply, request = submit(lab, lab.mk, "mk-manager", kind="pos.refund_issued", when=at, **fields)
        assert reply.status_code == 202 and decide(lab, lab.mk, "regional-manager", request).status_code == 200


def test_historical_coverage_survives_disabling_a_counter(lab):
    import csv
    import io
    stamp = (utc() - timedelta(days=48)).replace(hour=2, minute=0, second=0, microsecond=0)
    day = stamp.astimezone(HK).date()
    coverage = event("footfall.coverage_minute", stamp + timedelta(minutes=1), minute_start_utc=stamp.isoformat(),
                     processed_seconds=60, expected_in=0, expected_out=0)
    assert batch(lab, "st-01", coverage)[0]["status"] == "accepted"
    params = {"from": str(day)}
    def traffic():
        return report(lab, lab.st, "st-manager", **params).json()["rows"][0]
    before = traffic()
    assert (before["covered_device_minutes"], before["expected_device_minutes"]) == (1, 1440)
    device = lab.devices["st-01"]["X-Device-ID"]
    with lab.owner.begin() as db:
        run(db, "UPDATE device_credentials SET active=false WHERE device_id=:device", device=device)
    try:
        assert traffic() == before
    finally:
        with lab.owner.begin() as db:
            run(db, "UPDATE device_credentials SET active=true WHERE device_id=:device", device=device)
    missing = {"from": str(day - timedelta(days=1))}
    compare = api(lab, "GET", "/reports/compare", "regional-manager", params={**missing, "store_id":lab.st}).json()
    assert compare["rows"][0]["in"] is None and compare["rows"][0]["out"] is None
    raw_csv = report(lab, lab.st, "st-manager", "export.csv", **missing).text
    exported = next(csv.DictReader(io.StringIO(raw_csv.lstrip("\ufeff"))))
    assert exported["in"] == exported["out"] == ""
    assert exported["coverage_status"] == "unknown"


def test_approval_queue_surfaces_oldest_and_all_pages(lab):
    ids = []
    for _ in range(101):
        response, request_id = submit(lab, lab.st, "st-employee", in_delta=1, out_delta=0)
        assert response.status_code == 202
        ids.append(request_id)
    path = f"/stores/{lab.st}/changes"
    first = api(lab, "GET", path, "st-manager", params={"limit":100}).json()
    assert first["pending"] >= 101 and ids[0] in [row["id"] for row in first["rows"]]
    all_ids = []
    for offset in range(0, first["total"], 100):
        page = api(lab, "GET", path, "st-manager", params={"offset":offset}).json()
        all_ids.extend(row["id"] for row in page["rows"])
    assert len(set(all_ids)) == first["total"] and set(ids) <= set(all_ids)
    assert decide(lab, lab.st, "st-manager", ids[0]).status_code == 200
