"""Regression tests use temporary storage and never alter the real accounts."""
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from vision.line_counter import LineCrossingCounter
from standalone.src.database_manager import DatabaseManager
from standalone.app import Member, User, bcrypt, create_app, db

def positions(counter, values, identity=1, start=0):
    events = []
    for i, value in enumerate(values):
        point = (value, 0.8) if counter.axis == "x" else (0.5, value)
        events.extend(counter.update([(identity, *point)], now=start+i*0.1))
    return events

def test_forward_return_and_multiple_passages():
    counter = LineCrossingCounter()
    events = positions(counter, [0.2,0.2,0.4,0.5,0.7,0.7,0.8,0.7,0.4,0.3,0.2,0.7,0.8])
    assert [e["direction"] for e in events] == ["left_to_right", "right_to_left", "left_to_right"]

def test_no_global_cooldown_for_a_crowd():
    counter = LineCrossingCounter()
    events = []
    for frame, x in enumerate([0.2,0.2,0.3,0.7,0.7]):
        events += counter.update([(i,x,0.8) for i in range(12)], now=frame*0.05)
    assert len(events) == 12
    assert len({e["event_id"] for e in events}) == 12

def test_both_directions_same_frame():
    counter = LineCrossingCounter()
    events = []
    for frame, x in enumerate([0.2,0.2,0.3,0.7,0.7]):
        events += counter.update([(1,x,0.8),(2,1-x,0.8)], now=frame*0.1)
    assert sorted(e["direction"] for e in events) == ["left_to_right","right_to_left"]

def test_deadband_jitter_does_not_count():
    counter = LineCrossingCounter()
    assert not positions(counter, [0.2,0.2,0.48,0.51,0.49,0.53,0.47,0.52,0.2,0.2])

def test_single_noisy_detection_is_not_a_crossing():
    counter = LineCrossingCounter()
    assert not positions(counter, [0.2,0.2,0.8,0.2,0.2,0.8,0.2])

def test_disappeared_track_is_not_extrapolated():
    counter = LineCrossingCounter()
    assert not positions(counter, [0.2,0.2,0.42])
    assert counter.update([], now=1) == []
    assert counter.update([], now=2) == []

def test_short_occlusion_same_identity_can_continue():
    counter = LineCrossingCounter()
    positions(counter, [0.2,0.2,0.3])
    counter.update([], now=1)
    events = positions(counter, [0.7,0.7], start=1.1)
    assert len(events) == 1

def test_expired_identity_does_not_bridge_a_long_gap():
    counter = LineCrossingCounter(max_idle=2)
    positions(counter, [0.2,0.2,0.3])
    assert not positions(counter, [0.7,0.7], start=8)

def test_skipped_middle_frames_still_allow_observed_crossing():
    assert len(positions(LineCrossingCounter(), [0.2,0.2,0.8,0.8])) == 1

def test_roi_excludes_people_outside_door():
    counter = LineCrossingCounter(roi=(0.3,0.7))
    assert not positions(counter, [0.2,0.2,0.8,0.8])
    assert len(counter.tracks) == 0

def test_roi_exit_clears_armed_state():
    counter = LineCrossingCounter(roi=(0.3,0.9))
    positions(counter, [0.2,0.2])
    counter.update([(1,0.5,0.1)], now=0.3)
    assert not positions(counter, [0.8,0.8], start=0.4)

def test_horizontal_crossing():
    events = positions(LineCrossingCounter(axis="y"), [0.2,0.2,0.8,0.8])
    assert len(events) == 1

@pytest.mark.parametrize("cfg", [
    {"axis":"z"}, {"position":float("nan")}, {"band":0},
    {"roi":(0.8,0.2)}, {"position":0.1,"band":0.15},
])
def test_invalid_counter_settings(cfg):
    with pytest.raises(ValueError):
        LineCrossingCounter(**cfg)

def test_storage_persists_and_deduplicates(tmp_path):
    path = tmp_path/"analytics.db"
    store = DatabaseManager(path, import_archives=False)
    event = {"event_id":"session:1","direction":"left_to_right","track_id":7}
    store.record_crossings([event,event])
    assert DatabaseManager(path, import_archives=False).get_counts()["left_to_right"] == 1
    assert store.add_record("Test","Happy",0.8)
    assert not store.add_record("Test","Happy",0.8)
    assert store.get_records()[0]["name"] == "Test"
    assert store.add_record("同名", "Happy", 0.9, owner_id=1, person_id="a")
    assert store.add_record("同名", "Happy", 0.9, owner_id=1, person_id="b")
    assert not store.add_record("改名", "Happy", 0.9, owner_id=1, person_id="a")
    assert {r["person_id"] for r in store.get_records(owner_id=1)} == {"a", "b"}
    store.reset_counts()
    assert store.get_counts()["left_to_right"] == 0

def test_concurrent_events_are_not_lost(tmp_path):
    store = DatabaseManager(tmp_path/"analytics.db", import_archives=False)
    def record(i):
        store.record_crossings([{"event_id":str(i),"direction":"right_to_left","track_id":i}])
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(record, range(30)))
    assert store.get_counts()["right_to_left"] == 30

@pytest.fixture
def application(tmp_path):
    app = create_app({
        "TESTING":True, "SECRET_KEY":"test-only", "WTF_CSRF_ENABLED":False,
        "SQLALCHEMY_DATABASE_URI":"sqlite:///" + (tmp_path/"accounts.db").as_posix(),
        "PHOTO_DIR":str(tmp_path/"photos"),"LOCAL_DATA_DIR":str(tmp_path/"local"),
        "ANALYTICS_DB":str(tmp_path/"analytics.db"),
    })
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()

@pytest.fixture
def client(application):
    client = application.test_client()
    client.post("/register",data={"username":"tester","password":"password123"})
    client.post("/login",data={"username":"tester","password":"password123"})
    return client

def test_public_health_and_auth_redirect(application):
    client=application.test_client()
    assert client.get("/health").json["database"] == "sqlite"
    response=client.get("/clients")
    assert response.status_code == 302 and "/login" in response.location
    assert client.post("/face/process_frame").status_code == 401

def test_registration_and_duplicate_validation(application):
    client=application.test_client()
    assert client.post("/register",data={"username":"tester","password":"password123"}).status_code == 302
    response=client.post("/register",data={"username":"tester","password":"password123"})
    assert response.status_code == 200
    with application.app_context():
        assert User.query.count() == 1

@pytest.mark.parametrize("path", ["/","/dashboard","/clients","/upload","/setting","/face/","/face/records","/flow/","/flow/records"])
def test_pages_render_without_external_resources(client,path):
    response=client.get(path)
    assert response.status_code == 200
    assert b"https://" not in response.data
    assert b"http://" not in response.data
    assert b"data-port" not in response.data

def test_invalid_images_are_rejected_before_model_load(client):
    assert client.post("/face/process_frame").status_code == 400
    assert client.post("/flow/process_flow_frame",data={"image":(io.BytesIO(b"not an image"),"bad.jpg")}).status_code == 400
    assert client.post("/upload",data={"name":"Test","contact":"x","age":"20","gender":"Male","file":(io.BytesIO(b"bad"),"bad.jpg")}).status_code == 400

def test_photo_file_limit_excludes_multipart_headers(client, application, monkeypatch):
    import cv2
    import numpy as np

    monkeypatch.setattr("face_recognition.face_locations", lambda *_args, **_kwargs: [(0, 10, 10, 0)])
    raw = cv2.imencode(".jpg", np.zeros((20, 20, 3), dtype=np.uint8))[1].tobytes()
    exact = raw.ljust(application.config["PHOTO_LIMIT"], b"0")
    fields = {"name": "Photo draft", "contact": "retained", "age": "24", "gender": "Female"}
    def upload(content):
        return client.post("/upload", data={**fields, "file": (io.BytesIO(content), "photo.jpg")})
    assert upload(exact).status_code == 302
    invalid = upload(exact + b"1")
    assert invalid.status_code == 400 and b"Photo draft" in invalid.data and b"retained" in invalid.data


def test_settings_persistence_and_daily_reset(client,application):
    response=client.post("/flow/settings",json={"axis":"y","line_position":0.6,"dead_band":0.05,"roi_start":0.2,"roi_end":0.9})
    assert response.status_code == 200
    assert response.json["axis"] == "y"
    path=Path(application.config["LOCAL_DATA_DIR"])/"flow-settings.json"
    assert json.loads(path.read_text())["line_position"] == 0.6
    assert client.post("/flow/settings",json={"axis":"bad"}).status_code == 400
    assert client.post("/flow/reset_counters").json["left_to_right"] == 0

def test_account_changes_and_logout(client,application):
    assert client.post("/change-username",data={"new_username":"tester2"}).status_code == 302
    client.post("/change-password",data={"current_password":"password123","new_password":"newpassword123"})
    client.post("/logout")
    assert client.get("/dashboard").status_code == 302
    assert client.post("/login",data={"username":"tester2","password":"newpassword123"}).status_code == 302

def test_member_ownership(client,application):
    with application.app_context():
        other=User(username="other",password=bcrypt.generate_password_hash("password123").decode())
        db.session.add(other);db.session.flush()
        member=Member(name="Other",contact="x",age=20,gender="Other",image_path="none.jpg",user_id=other.id)
        db.session.add(member);db.session.commit()
        member_id=member.id
    assert client.get(f"/client/{member_id}").status_code == 404
    assert client.delete(f"/client/{member_id}").status_code == 404

def test_gallery_updates_modified_deleted_and_renamed_photos(tmp_path):
    import numpy as np
    from standalone.src.face_recognizer import FaceRecognizer
    class Backend:
        calls=0
        @staticmethod
        def load_image_file(path): return Path(path).read_bytes()
        @staticmethod
        def face_locations(image,**kwargs): return [(0,1,1,0)]
        def face_encodings(self,image,**kwargs):
            self.calls+=1
            return [np.ones(128)*image[0]]
    photos=tmp_path/"photos";photos.mkdir()
    path=photos/"person.jpg";path.write_bytes(b"A")
    backend=Backend()
    gallery=FaceRecognizer(tmp_path/"cache.json",backend)
    gallery.load_known_faces(photos,{"person.jpg":"Alice"})
    assert gallery.known_face_names == ["Alice"] and backend.calls == 1
    gallery.load_known_faces(photos,{"person.jpg":"New name"})
    assert gallery.known_face_names == ["New name"] and backend.calls == 1
    path.write_bytes(b"BB")
    gallery.load_known_faces(photos)
    assert backend.calls == 2 and gallery.known_face_encodings[0][0] == ord("B")
    path.unlink();gallery.load_known_faces(photos)
    assert gallery.known_face_names == []

@pytest.mark.parametrize("name", ["    ", " abc "])
def test_whitespace_cannot_bypass_username_length(application,name):
    client=application.test_client()
    response=client.post("/register",data={"username":name,"password":"password123"})
    assert response.status_code==200
    with application.app_context():
        assert User.query.count()==0


@pytest.mark.parametrize("commit_first", [False, True])
def test_local_crossing_retry_preserves_id_time_and_totals(tmp_path, monkeypatch, commit_first):
    from datetime import datetime, timezone
    import sqlite3
    from types import SimpleNamespace

    import numpy as np
    from vision.flow import FlowCounter, FrameWriteError

    store = DatabaseManager(tmp_path / "flow.db", import_archives=False)
    model = SimpleNamespace(track=lambda *args, **kwargs: [SimpleNamespace(boxes=None)])
    counter = FlowCounter(store, model=model, settings_path=tmp_path / "settings.json")
    update = counter.counter.update
    positions = iter([0.2, 0.2, 0.8, 0.8, 0.3, 0.3])
    monkeypatch.setattr(counter.counter, "update", lambda _, now: update([(4, next(positions), 0.8)], now))
    observed = datetime(2025, 4, 30, 15, 59, 59, tzinfo=timezone.utc)
    frame = np.zeros((20, 20, 3), dtype=np.uint8)
    def send(index):
        return counter.process_frame(frame, "replay", index, observed_at=observed)
    for index in (1, 2, 3):
        send(index)

    record = store.record_crossings
    attempts = []
    def intermittent(events, *args, **kwargs):
        attempts.append((events[0]["event_id"], kwargs["observed_at"]))
        if len(attempts) == 1:
            if commit_first:
                record(events, *args, **kwargs)
            raise sqlite3.OperationalError("test interruption")
        return record(events, *args, **kwargs)

    monkeypatch.setattr(store, "record_crossings", intermittent)
    with pytest.raises(FrameWriteError):
        send(4)
    recovered = send(4)
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert recovered["session_left_to_right"] == 1 and len(recovered["events"]) == 1
    assert send(4)["session_left_to_right"] == 1
    send(5)
    assert send(6)["session_right_to_left"] == 1
    with store.connection() as db:
        rows = db.execute("SELECT direction,date,time FROM flow_events ORDER BY rowid").fetchall()
    assert [tuple(r) for r in rows] == [(d, "2025-04-30", "23:59:59") for d in ("left_to_right", "right_to_left")]
    assert store.get_counts("2025-04-30") == {"date":"2025-04-30", "left_to_right":1, "right_to_left":1}


def test_pending_last_frame_retries_after_stop(tmp_path, monkeypatch):
    import sqlite3
    from threading import Event

    from vision.flow import FlowCounter, FrameWriteError
    from datetime import datetime, timezone

    store = DatabaseManager(tmp_path / "flow.db", import_archives=False)
    counter = FlowCounter(store, settings_path=tmp_path / "settings.json")
    counter.stream_id = "ending"
    event = {"event_id": "ending:1", "track_id": 1, "direction": "left_to_right"}
    counter.pending_frame = ("ending", [event], "x", datetime.now(timezone.utc), False, None)
    record = store.record_crossings
    saved = Event()
    def write(*args, **kwargs):
        if counter.stream_id:
            raise sqlite3.OperationalError("busy")
        record(*args, **kwargs)
        saved.set()
    monkeypatch.setattr(store, "record_crossings", write)
    with counter.lock, pytest.raises(FrameWriteError):
        counter.flush_pending()
    counter.release_stream("ending")
    assert saved.wait(6)
    assert store.get_counts()["left_to_right"] == 1
    assert counter.stats()["session_left_to_right"] == 0


def test_retired_legacy_photos_follow_filesystem_identity(application, client, monkeypatch):
    from standalone.app import RetiredPhoto
    directory = Path(application.config["PHOTO_DIR"])
    upper, lower = directory/"A.jpg", directory/"a.jpg"
    upper.write_bytes(b"first")
    lower.write_bytes(b"second")
    shared = upper.samefile(lower)
    with application.app_context():
        user_id = User.query.filter_by(username="tester").one().id
        people = [Member(name=name, contact="test", age=24, gender="Other", image_path=name, user_id=user_id)
                  for name in ("A.jpg", "a.jpg")]
        db.session.add_all(people)
        db.session.commit()
        first, last = [person.id for person in people]
    assert client.delete(f"/client/{first}").status_code == 200
    assert upper.exists() == shared and lower.exists()

    unlink = Path.unlink
    def busy(path, **kwargs):
        if path == lower:
            raise PermissionError("photo is open")
        return unlink(path, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", busy)
        assert client.delete(f"/client/{last}").status_code == 200
    with application.app_context():
        assert db.session.get(RetiredPhoto, "a.jpg") is not None
    assert client.get("/display/a.jpg").status_code == 404
    assert client.get(f"/client/{last}").status_code == 404
    assert not lower.exists()
    with application.app_context():
        assert RetiredPhoto.query.count() == 0
