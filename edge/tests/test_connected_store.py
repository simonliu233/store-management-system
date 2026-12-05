"""Connected store regressions, including optional real two-store replay."""
import io
from shutil import copyfile
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

EDGE = Path(__file__).resolve().parents[1]

from edge.src.traffic_storage import TrafficStorage  # noqa: E402
from edge.src.multistore.central import CentralClient, CentralError  # noqa: E402
from edge.src.multistore.config import DeviceConfig  # noqa: E402
from edge.src.multistore.coverage import close_minutes  # noqa: E402
from edge.src.multistore.member_service import face_sample  # noqa: E402
from edge.src.multistore.outbox import Outbox  # noqa: E402
from edge.src.multistore.pos_demo import stage  # noqa: E402
from edge.src.multistore.sync import Sync  # noqa: E402


@pytest.fixture
def settings(tmp_path):
    key = tmp_path / "device.key"
    key.write_text("x" * 43, encoding="ascii")
    return DeviceConfig(uuid4(), uuid4(), "驗收門店", "http://127.0.0.1:8000", key,
                        tmp_path / "edge", "Asia/Hong_Kong", "HKD", True, 1, True)


def crossing(name="trace:1", direction="left_to_right"):
    return {"event_id": name, "direction": direction, "track_id": 1}


def test_outbox_and_crossing_share_one_sqlite_transaction(settings, monkeypatch):
    db = TrafficStorage(settings)
    at = datetime.now(timezone.utc)

    def write_failed(*_):
        raise sqlite3.OperationalError("simulated storage failure")

    with monkeypatch.context() as patch:
        patch.setattr("edge.src.traffic_storage.enqueue", write_failed)
        with pytest.raises(sqlite3.OperationalError):
            db.record_crossings([crossing()], observed_at=at)
    assert db.get_counts()["left_to_right"] == 0
    assert db.outbox.counts() == {}
    db.record_crossings([crossing()], observed_at=at)
    db.record_crossings([crossing()], observed_at=at)
    assert db.outbox.counts() == {"pending": 1}
    with pytest.raises(ValueError):
        Outbox(replace(settings, id=uuid4()))


def test_calibration_midnight_and_persisted_coverage(settings):
    start = datetime(2026, 12, 2, 15, 59, tzinfo=timezone.utc)
    original = TrafficStorage(settings)
    events = [crossing(str(n)) for n in range(3)] + [crossing("ret", "right_to_left")]
    original.record_crossings(events, observed_at=start, live=True)
    for second in range(1, 60):
        original.record_crossings([], observed_at=start + timedelta(seconds=second), live=True)
    queue = Outbox(settings)
    close_minutes(queue, start + timedelta(minutes=2))
    rows = queue.due(start + timedelta(minutes=2))
    payloads = [json.loads(row["payload_json"]) for row in rows]
    assert [row["direction"] for row in payloads[:4]] == ["in", "in", "in", "out"]
    assert payloads[-1] == {"minute_start_utc": "2026-12-02T15:59:00.000000+00:00",
                            "processed_seconds": 60, "expected_in": 3, "expected_out": 1}
    assert original.get_counts("2026-12-02")["left_to_right"] == 3
    assert original.get_counts("2026-12-03")["left_to_right"] == 0

    reversed_settings = replace(settings, data_dir=settings.data_dir.parent / "reverse",
                                forward_is_entry=False, counter_revision=2)
    inverse = TrafficStorage(reversed_settings)
    inverse.record_crossings(events, observed_at=start)
    output = [json.loads(row["payload_json"]) for row in inverse.outbox.due(start)]
    assert [row["direction"] for row in output] == ["out", "out", "out", "in"]
    assert {row["counter_revision"] for row in output} == {2}


def test_lost_receipt_auth_restart_and_quarantine(settings):
    queue = Outbox(settings)
    now = datetime.now(timezone.utc)
    first, invalid = uuid4(), uuid4()
    for identifier in (first, invalid):
        queue.enqueue(identifier, "footfall.crossed", now, {"direction": "in", "counter_revision": 1})

    class Central:
        pushes = 0

        def call(self, _method, path, body):
            if path.endswith("heartbeat"):
                return {"clock_skew_seconds": 0}
            self.pushes += 1
            if self.pushes == 1:
                raise CentralError(401)
            if self.pushes == 2:
                # The central database committed, but the device lost the HTTP response.
                raise CentralError()
            return {"results": [{"event_id": row["event_id"],
                                 "status": "duplicate" if row["event_id"] == str(first) else "rejected",
                                 "reason_code": "invalid_event"} for row in body["events"]]}

    central = Central()
    Sync(queue, central).run_once(now)
    assert queue.counts() == {"pending": 2} and queue.state()["sync_state"] == "auth_paused"
    Sync(Outbox(settings), central).run_once(now + timedelta(seconds=31))
    assert queue.counts() == {"pending": 2}
    Sync(Outbox(settings), central).run_once(now + timedelta(seconds=40))
    assert queue.counts() == {"acked": 1, "quarantined": 1}


def test_pos_stages_once_and_rejects_expired_grant(settings):
    queue = Outbox(settings)
    now = datetime.now(timezone.utc)
    grant = {"issued_at": (now - timedelta(seconds=5)).isoformat(),
             "expires_at": (now + timedelta(seconds=10)).isoformat(), "grant_id": str(uuid4())}
    values = {"kind": "payment", "order": "receipt-1", "amount_minor": 12000, "reason": "驗收"}
    first = stage(queue, "employee", grant, None, values)
    again = stage(queue, "employee", grant, None, values)
    assert first["request_id"] == again["request_id"] and again["status"] == "already_queued"
    assert queue.counts() == {"pending": 1}
    with pytest.raises(ValueError):
        stage(queue, "employee", grant, None, {**values, "amount_minor": 8000})
    with pytest.raises(ValueError):
        stage(queue, "employee", {**grant, "expires_at": now.isoformat()}, None, {**values, "order": "receipt-2"})


def test_return_stages_once_without_inventing_a_refund(settings):
    queue = Outbox(settings)
    now = datetime.now(timezone.utc)
    grant = {"issued_at": (now - timedelta(seconds=5)).isoformat(),
             "expires_at": (now + timedelta(seconds=30)).isoformat(), "grant_id": str(uuid4())}
    values = {"kind": "return", "order": "receipt-1", "return_no": "return-1", "quantity": 3, "reason": "驗收"}
    first = stage(queue, "employee", grant, None, values)
    again = stage(queue, "employee", grant, None, values)
    assert first["request_id"] == again["request_id"] and again["status"] == "already_queued"
    with pytest.raises(ValueError):
        stage(queue, "employee", grant, None, {**values, "quantity": 4})
    saved = json.loads(queue.due(now + timedelta(seconds=1))[0]["payload_json"])["change"]
    assert saved["kind"] == "pos.return_recorded"
    assert saved["payload"] == {"pos_order_no": "receipt-1", "pos_return_no": "return-1", "quantity": 3}


@pytest.mark.parametrize("faces", [0, 2])
def test_face_sample_requires_one_face(monkeypatch, faces):
    monkeypatch.setattr("edge.src.multistore.member_service.frame_features",
                        lambda _frame: ([(0, 1, 1, 0)] * faces, [], 1.0))
    with pytest.raises(ValueError, match="會員碼"):
        face_sample(object())


def active_demo():
    configured = os.getenv("OPS_EDGE_VERIFY_DEMO")
    if configured is None:
        pytest.skip("Start the local central service and set OPS_EDGE_VERIFY_DEMO to the demo settings directory.")
    path = Path(configured)
    accounts = json.loads((path / "accounts.json").read_text(encoding="utf-8"))
    return path, accounts


def test_actual_synthetic_video_from_both_edge_devices(tmp_path):
    home, accounts = active_demo()

    import cv2
    import torch
    from edge.app import create_app

    torch.set_num_threads(4)
    for code in ("mk", "st"):
        settings = replace(DeviceConfig.read(home / (code + "-01.json")), data_dir=tmp_path / code)
        app = create_app({"TESTING": True, "SECRET_KEY": "edge-test-only", "WTF_CSRF_ENABLED": False,
                          "EDGE_DEVICE": settings})
        browser = app.test_client()
        server = CentralClient(settings)
        manager = code + "-manager"
        staff = {"username": manager, "password": accounts["staff"][manager]}
        token = server.call("POST", "/api/v1/auth/login", staff, device=False)["access_token"]
        current_day = datetime.now(ZoneInfo(settings.timezone)).date()

        def totals():
            response = server.call("GET", f"/api/v1/stores/{settings.store_id}/footfall?from={current_day}",
                                   token=token, device=False)
            return response["rows"][0]

        before = totals()
        assert browser.post("/store/sign-in", data=staff).status_code == 302
        assert browser.get("/face/").status_code == 404
        video = tmp_path / "crossing.webm"
        copyfile(EDGE.parent / "validation/synthetic-crossing.webm", video)
        source = cv2.VideoCapture(str(video))
        assert source.isOpened()
        count, crossings = 0, []
        try:
            while True:
                ok, frame = source.read()
                if not ok:
                    break
                count += 1
                encoded = cv2.imencode(".jpg", frame)[1].tobytes()
                reply = browser.post("/flow/process_flow_frame", data={"source": "video",
                    "image": (io.BytesIO(encoded), "frame.jpg"), "stream_id": "connected-replay",
                    "frame_index": str(count)})
                assert reply.status_code == 200, reply.json
                crossings.extend(reply.json["events"])
        finally:
            source.release()
        assert count == 80 and sorted(row["store_direction"] for row in crossings) == ["in", "out"]
        assert browser.post("/flow/reset_counters").json["session_left_to_right"] == 0
        queue = Outbox(settings)
        assert queue.counts() == {"pending": 2}
        Sync(queue).run_once()
        with queue.connection() as local_db:
            crossings_acked = local_db.execute("""SELECT count(*) FROM outbox_events
                WHERE event_type = 'footfall.crossed' AND state = 'acked'""").fetchone()[0]
        assert crossings_acked == 2
        assert set(queue.counts()) == {"acked"}
        after = totals()
        assert (after["in"] - before["in"], after["out"] - before["out"]) == (1, 1)



def test_provisioned_camera_rechecks_authority_and_preserves_offline_collection(settings, monkeypatch):
    from edge.app import create_app
    from edge.src.multistore.workbench import Operator

    app = create_app({"TESTING": True, "SECRET_KEY": "edge-test-only", "WTF_CSRF_ENABLED": False,
                      "EDGE_DEVICE": replace(settings, demo_frames=False, camera_index=2)})
    workbench = app.extensions["store_workbench"]
    profile = {"role": "store_manager", "stores": [{"id": str(settings.store_id)}],
               "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
    operator = Operator("synthetic-token", profile)
    workbench.operators["test-session"] = operator
    browser = app.test_client()
    with browser.session_transaction() as session:
        session["store_session"] = "test-session"
    calls = []
    online = True

    def central_profile(*_args, **_options):
        if not online:
            raise CentralError()
        return profile

    counter = app.extensions["flow_counter"]

    def camera(stream, index):
        calls.append((stream, index))
        return {"ok": True}

    monkeypatch.setattr(workbench.client, "call", central_profile)
    monkeypatch.setattr(counter, "start_camera", lambda stream: setattr(counter, "stream_id", stream))
    monkeypatch.setattr(counter, "process_camera", camera)
    preview = "/flow/camera_preview?stream_id=hardware"
    assert browser.get(preview).status_code == 403
    assert browser.post("/flow/start_camera", data={"stream_id": "hardware"}).status_code == 200
    denied_upload = browser.post("/flow/process_flow_frame", data={
        "stream_id": "hardware", "source": "camera", "image": (io.BytesIO(b"demo"), "f.jpg")})
    assert denied_upload.status_code == 403 and not calls
    reply = browser.post("/flow/process_flow_frame", data={"stream_id": "hardware", "frame_index": "1"})
    assert reply.status_code == 200 and reply.json == {"ok": True}

    online = False
    operator.checked_at = 0
    offline = browser.post("/flow/process_flow_frame", data={"stream_id": "hardware", "frame_index": "2"})
    assert offline.json == {"collection_only": True}
    assert browser.get(preview).status_code == 503
    assert browser.post("/flow/process_flow_frame", data={"stream_id": "other", "frame_index": "1"}).status_code == 403
    assert calls == [("hardware", 1), ("hardware", 2)]

    online = True
    profile = {**profile, "role": "employee"}
    operator.checked_at = 0
    assert browser.post("/flow/process_flow_frame", data={"stream_id": "hardware", "frame_index": "3"}).status_code == 403
    assert browser.get("/flow/").status_code == 403


def test_camera_preview_keeps_advancing_while_yolo_is_blocked(settings, monkeypatch):
    import cv2
    import numpy as np
    from edge.app import create_app
    from edge.src.multistore.workbench import Operator

    running_inference, resume_inference, camera_released = Event(), Event(), Event()

    class SyntheticCamera:
        def __init__(self, index):
            assert index == 2
            self.number = 0

        def read(self):
            self.number += 1
            return True, np.full((48, 64, 3), (self.number * 11) % 240, dtype=np.uint8)

        def release(self):
            camera_released.set()

    class SlowTracker:
        def track(self, frame, **_options):
            running_inference.set()
            assert resume_inference.wait(6)
            return [SimpleNamespace(boxes=None)]

    monkeypatch.setattr(cv2, "VideoCapture", SyntheticCamera)
    app = create_app({"TESTING": True, "SECRET_KEY": "edge-test-only", "WTF_CSRF_ENABLED": False,
                      "EDGE_DEVICE": replace(settings, demo_frames=False, camera_index=2)})
    counter = app.extensions["flow_counter"]
    counter.model = SlowTracker()
    workbench = app.extensions["store_workbench"]
    profile = {"role": "store_manager", "stores": [{"id": str(settings.store_id)}],
               "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()}
    workbench.operators["test-session"] = Operator("synthetic-token", profile)
    monkeypatch.setattr(workbench.client, "call", lambda *_args, **_options: profile)

    def signed_in():
        browser = app.test_client()
        with browser.session_transaction() as session:
            session["store_session"] = "test-session"
        return browser

    def snapshot(after=""):
        browser = signed_in()
        for _ in range(50):
            response = browser.get("/flow/camera_preview", query_string={"stream_id": "camera-a", "after": after})
            if response.status_code == 200:
                assert response.mimetype == "image/jpeg" and response.headers["Cache-Control"] == "no-store"
                return response.headers["X-Frame-Sequence"], response.data
            assert response.status_code == 204
            time.sleep(0.02)
        pytest.fail("No new preview frame arrived.")

    stream = {"stream_id": "camera-a"}
    browser = signed_in()
    assert browser.post("/flow/start_camera", data=stream).status_code == 200
    try:
        first_sequence, _ = snapshot()
        with ThreadPoolExecutor(max_workers=2) as executor:
            inference = executor.submit(lambda: signed_in().post(
                "/flow/process_flow_frame", data={**stream, "frame_index": "1"}))
            try:
                assert running_inference.wait(2)
                seq_a, image_a = executor.submit(snapshot, first_sequence).result(timeout=2)
                seq_b, image_b = executor.submit(snapshot, seq_a).result(timeout=2)
                assert int(seq_b) > int(seq_a) > int(first_sequence)
                assert image_a != image_b and not inference.done()
            finally:
                resume_inference.set()
            response = inference.result(timeout=2)
            assert response.status_code == 200 and response.json["boxes"] == []
            assert "preview_jpeg" not in response.json
    finally:
        assert browser.post("/flow/stop_camera", data=stream).status_code == 200
    assert camera_released.wait(2)


def test_employee_visible_queue_is_current_business_day(settings):
    queue = Outbox(settings)
    current = datetime.now(timezone.utc)
    queue.enqueue(uuid4(), "footfall.crossed", current, {"direction": "in", "counter_revision": 1})
    queue.enqueue(uuid4(), "footfall.crossed", current - timedelta(days=1),
                  {"direction": "out", "counter_revision": 1})
    assert queue.counts() == {"pending": 2}
    assert queue.counts(today_only=True) == {"pending": 1}


def test_pos_binds_the_confirmed_member_selected_by_the_tab(settings):
    queue = Outbox(settings)
    now = datetime.now(timezone.utc)
    expiry = (now + timedelta(minutes=5)).isoformat()
    issued = (now - timedelta(seconds=5)).isoformat()
    grant = {"issued_at": issued, "expires_at": expiry, "grant_id": str(uuid4())}
    check = {"verified_at": issued, "expires_at": expiry, "member_check_id": str(uuid4())}
    reference = str(uuid4())
    values = {"kind": "payment", "order": "member-payment", "amount_minor": 100, "reason": "驗收",
              "include_member": True, "member_request_id": reference}
    with pytest.raises(ValueError, match="會員確認已變更"):
        stage(queue, "employee", grant, check, values, current_check_request=str(uuid4()))
    assert queue.counts() == {}
    saved = stage(queue, "employee", grant, check, values, current_check_request=reference)
    copied = stage(queue, "employee", grant, None, values)
    assert copied["request_id"] == saved["request_id"] and copied["status"] == "already_queued"
    payload = json.loads(queue.due(now + timedelta(seconds=1))[0]["payload_json"])["change"]["payload"]
    assert payload["member_check_id"] == check["member_check_id"]


def test_connected_image_dimensions_checked_before_decoder(settings, monkeypatch):
    import cv2
    from flask import Flask
    from PIL import Image
    from edge.flow_counter import decode_image

    edge = Flask(__name__)
    edge.config["EDGE_DEVICE"] = settings
    with monkeypatch.context() as patch:
        def post_decode_is_not_allowed(*_):
            pytest.fail("Reject the image dimensions before calling the full decoder")

        class ImageHeader:
            size = (4097, 4097)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

        patch.setattr(Image, "open", lambda *_args, **_kw: ImageHeader())
        patch.setattr(cv2, "imdecode", post_decode_is_not_allowed)
        with edge.test_request_context(method="POST", data={"image": (io.BytesIO(b"demo"), "preview.jpg")}):
            with pytest.raises(ValueError, match="圖片過大"):
                decode_image()


def test_real_midnight_backfill_with_lost_receipt(tmp_path):
    home, accounts = active_demo()
    settings = replace(DeviceConfig.read(home / "mk-01.json"), data_dir=tmp_path / "offline")
    http = CentralClient(settings)
    token = http.call("POST", "/api/v1/auth/login", {"username": "mk-manager",
                      "password": accounts["staff"]["mk-manager"]}, device=False)["access_token"]
    today = datetime.now(ZoneInfo(settings.timezone)).date()
    def count(day):
        report = http.call("GET", f"/api/v1/stores/{settings.store_id}/footfall?from={day}",
                           token=token, device=False)
        return report["rows"][0]["in"]

    # Repeated runs share seeded devices. Use an unused business day
    # so an earlier run's minute-coverage event does not affect this case.
    day = next((today - timedelta(days=offset) for offset in range(1, 366)
                if count(today - timedelta(days=offset)) == 0), None)
    assert day is not None, "Use a fresh demo dataset for the historical replay"
    following_day = day + timedelta(days=1)
    before, next_day_total = count(day), count(following_day)
    at = datetime.fromisoformat(f"{day}T23:59:10+08:00").astimezone(timezone.utc)
    store = TrafficStorage(settings)
    marker = uuid4().hex
    store.record_crossings([crossing(f"{marker}:{n}") for n in range(10)], observed_at=at)
    assert count(day) == before

    class LoseResponse:
        def call(self, method, path, body):
            replied = http.call(method, path, body)
            if path.endswith("/events/batch"):
                receipts = {item["event_id"]: item["status"] for item in replied["results"]}
                assert all(receipts[item["event_id"]] == "accepted" for item in body["events"]
                           if item["type"] == "footfall.crossed")
                assert set(receipts.values()) <= {"accepted", "duplicate"}
                raise CentralError()
            return replied

    instant = datetime.now(timezone.utc)
    Sync(Outbox(settings), LoseResponse()).run_once(instant)
    assert count(day) == before + 10 and count(following_day) == next_day_total
    assert Outbox(settings).counts() == {"pending": 11}
    Sync(Outbox(settings)).run_once(instant + timedelta(seconds=10))
    assert Outbox(settings).counts() == {"acked": 11}
    assert count(day) == before + 10 and count(following_day) == next_day_total


def test_late_frame_reseals_minute_with_distinct_seconds(settings):
    start = datetime(2026, 12, 2, 15, 59, tzinfo=timezone.utc)
    database = TrafficStorage(settings)
    for second in range(59):
        database.record_crossings([], observed_at=start + timedelta(seconds=second), live=True)
    queue = database.outbox
    close_minutes(queue, start + timedelta(seconds=64))
    for _ in range(2):
        database.record_crossings([crossing()], observed_at=start + timedelta(seconds=59), live=True)
        close_minutes(queue, start + timedelta(seconds=66))
    with queue.connection() as db:
        payloads = [json.loads(row[0]) for row in db.execute(
            "SELECT payload_json FROM outbox_events WHERE event_type='footfall.coverage_minute' ORDER BY rowid")]
    assert [(p.get("revision", 1), p["processed_seconds"], p["expected_in"]) for p in payloads] == [(1, 59, 0), (2, 60, 1)]


def test_rejected_receipt_correction_and_retries(settings):
    queue = Outbox(settings)
    at = datetime.now(timezone.utc)
    grant = {"grant_id": str(uuid4()), "issued_at": (at - timedelta(minutes=1)).isoformat(),
             "expires_at": (at + timedelta(minutes=10)).isoformat()}
    draft = {"kind": "payment", "order": "R-10", "amount_minor": 1000, "reason": "原單"}
    original = stage(queue, "clerk", grant, None, draft)["request_id"]
    rejected = {"id": original, "status": "rejected"}
    assert stage(queue, "clerk", grant, None, draft, reviewed=rejected)["status"] == "rejected"
    correction = {**draft, "amount_minor": 1200, "reason": "依原單更正", "replaces": original}
    with pytest.raises(ValueError):
        stage(queue, "clerk", grant, None, correction, reviewed={"id": original, "status": "pending"})
    new = stage(queue, "clerk", grant, None, correction, reviewed=rejected)["request_id"]
    assert new != original
    assert stage(queue, "clerk", grant, None, correction)["request_id"] == new
    assert queue.counts() == {"pending": 2}
    revisions = [json.loads(row["payload_json"])["change"] for row in queue.due(at + timedelta(minutes=1))]
    assert [row["payload"]["amount_minor"] for row in revisions] == [1000, 1200]
    assert revisions[0]["effective_at"] == revisions[1]["effective_at"]


def test_sync_health_expires_while_central_login_still_works(settings, monkeypatch):
    from edge.app import create_app
    from edge.src.multistore.workbench import Operator

    app = create_app({"TESTING": True, "SECRET_KEY": "test", "EDGE_DEVICE": settings})
    workbench = app.extensions["store_workbench"]
    instant = datetime.now(timezone.utc)
    profile = {"role": "store_manager", "expires_at": (instant + timedelta(hours=1)).isoformat(),
               "stores": [{"id": str(settings.store_id)}]}
    workbench.operators["test"] = Operator("synthetic-token", profile)
    monkeypatch.setattr(workbench.client, "call", lambda *args, **kwargs: profile)
    browser = app.test_client()
    with browser.session_transaction() as session:
        session["store_session"] = "test"
    workbench.outbox.enqueue(uuid4(), "footfall.crossed", instant, {"direction": "in", "counter_revision": 1})
    Sync(workbench.outbox, client=workbench.client).heartbeat(instant)
    monkeypatch.setattr("edge.src.multistore.routes.utc_now", lambda: instant + timedelta(seconds=90))
    assert browser.get("/store/queue").json["sync_state"] == "online"
    monkeypatch.setattr("edge.src.multistore.routes.utc_now", lambda: instant + timedelta(seconds=91))
    stats = browser.get("/store/queue").json
    assert stats["sync_state"] == "offline" and stats["central_available"]
    assert stats["counts"]["pending"] == 1 and stats["last_heartbeat_at"] and stats["oldest_pending_at"]
