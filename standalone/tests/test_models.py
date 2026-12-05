"""Actual offline models and the complete enrollment/video API flow."""
import io
import os
from shutil import copyfile
from pathlib import Path

os.environ.setdefault("KERAS_BACKEND","torch")
os.environ.setdefault("YOLO_AUTOINSTALL","false")
BASE = Path(__file__).resolve().parents[1]

def test_actual_offline_models_and_complete_workflow(tmp_path,monkeypatch):
    import cv2
    import numpy as np
    import requests
    import torch
    from standalone.app import create_app,db
    torch.set_num_threads(4)
    def no_remote_requests(*args,**kwargs):
        raise AssertionError("The local workflow must not make HTTP requests")
    monkeypatch.setattr(requests.sessions.Session,"request",no_remote_requests)
    app=create_app({
        "TESTING":True,"SECRET_KEY":"integration-only","WTF_CSRF_ENABLED":False,
        "SQLALCHEMY_DATABASE_URI":"sqlite:///"+(tmp_path/"users.db").as_posix(),
        "PHOTO_DIR":str(tmp_path/"photos"),"LOCAL_DATA_DIR":str(tmp_path/"local"),
        "ANALYTICS_DB":str(tmp_path/"analytics.db"),
    })
    try:
        client=app.test_client()
        assert client.post("/register",data={"username":"integration","password":"testpassword123"}).status_code==302
        assert client.post("/login",data={"username":"integration","password":"testpassword123"}).status_code==302
        # Public package demo data keeps the published test independent of
        # the user's private enrollment photos.
        from importlib.metadata import distribution
        import face_recognition
        source = distribution("ultralytics").locate_file("ultralytics/assets/zidane.jpg")
        image = cv2.imdecode(np.frombuffer(source.read_bytes(), dtype=np.uint8), cv2.IMREAD_COLOR)
        assert image is not None, "Ultralytics public demo asset is missing"
        rgb = np.ascontiguousarray(image[:, :, ::-1])
        locations = face_recognition.face_locations(rgb, model="hog")
        assert locations, "The public demo image must contain a detectable face"
        top, right, bottom, left = max(locations, key=lambda box: (box[2]-box[0])*(box[1]-box[3]))
        margin = round(max(right-left, bottom-top)*0.2)
        crop = image[max(0,top-margin):min(image.shape[0],bottom+margin),
                     max(0,left-margin):min(image.shape[1],right+margin)]
        encoded_ok, encoded_photo = cv2.imencode(".jpg", crop)
        assert encoded_ok
        photo = encoded_photo.tobytes()
        response=client.post("/upload",data={"name":"Demo Person","contact":"test-only","age":"30","gender":"Female","file":(io.BytesIO(photo),"person.jpg")})
        assert response.status_code==302
        # Existing installations can contain non-UUID filenames and unrelated photos.
        from standalone.app import Member
        photos = Path(app.config["PHOTO_DIR"])
        with app.app_context():
            member = Member.query.one()
            member_id = member.id
            (photos / member.image_path).rename(photos / "old-person.jpg")
            member.image_path = "static/photo/old-person.jpg"
            db.session.commit()
        (photos / "unassigned.jpg").write_bytes(photo)
        response=client.post("/face/process_frame",data={"image":(io.BytesIO(photo),"face.jpg")})
        assert response.status_code==200,response.json
        face=response.json["faces"][0]
        assert face["name"]=="Demo Person"
        assert face["age"]!="Unknown" and face["gender"] in {"Male","Female"}
        assert response.json["emotion_available"] and face["emotion"]!="Unavailable"
        assert response.json["gallery_size"] == 1
        assert len(app.extensions["analytics"].get_records(owner_id=1))==1
        second = app.test_client()
        account = {"username":"second-account","password":"second-password"}
        second.post("/register", data=account)
        second.post("/login", data=account)
        for base in ("/display/", "/static/photo/"):
            with client.get(base + "old-person.jpg") as picture:
                assert picture.status_code == 200
            assert second.get(base + "old-person.jpg").status_code == 404
            assert client.get(base + "unassigned.jpg").status_code == 404
        reply = second.post("/face/process_frame", data={"image":(io.BytesIO(photo),"face.jpg")})
        assert reply.json["gallery_size"] == 0 and reply.json["faces"][0]["name"] == "Unknown"
        assert b"Demo Person" not in second.get("/face/records").data
        assert b"Demo Person" in client.get("/face/records").data
        assert not (Path(app.config["LOCAL_DATA_DIR"]) / "cache/face-encodings.json").exists()
        client.post("/face/process_frame", data={"image":(io.BytesIO(photo),"face.jpg")})
        # Exercise the real encoder while counting calls across consecutive frames.
        service = app.extensions["face_service"]
        calls = []
        encode = service.recognizer.backend.face_encodings
        def counted(*args, **kwargs):
            calls.append(1)
            return encode(*args, **kwargs)
        monkeypatch.setattr(service.recognizer.backend, "face_encodings", counted)
        def tracked(number, content=photo):
            reply = client.post("/face/process_frame", data={"image":(io.BytesIO(content), "f.jpg"),
                                "stream_id":"stream-a", "frame_index":str(number)})
            assert reply.status_code == 200
            return reply.json["faces"]
        assert tracked(1)[0]["similarity"] > 0
        assert tracked(2)[0]["name"] == "Demo Person" and len(calls) == 1
        empty = cv2.imencode(".jpg", np.zeros((480,640,3), np.uint8))[1].tobytes()
        assert tracked(3, empty) == []
        assert tracked(4)[0]["name"] == "Demo Person" and len(calls) == 2
        with app.app_context():
            from standalone.app import Member
            member_id=Member.query.one().id
        assert client.post(f"/client/{member_id}",data={"name":"Renamed Person","contact":"x","age":"31","gender":"Female"}).status_code==302
        response=client.post("/face/process_frame",data={"image":(io.BytesIO(photo),"face.jpg")})
        assert response.json["faces"][0]["name"]=="Renamed Person"
        assert client.delete(f"/client/{member_id}").json["success"]
        assert not (photos / "old-person.jpg").exists()
        assert client.get("/display/old-person.jpg").status_code == 404
        response=client.post("/face/process_frame",data={"image":(io.BytesIO(photo),"face.jpg")})
        assert response.json["faces"][0]["name"]=="Unknown" and response.json["gallery_size"]==0
        # A photo rejection preserves input, and replacing a valid photo keeps the record ID.
        fields = {"name":"Photo Replacement","contact":"keep-contact","age":"33","gender":"Other"}
        invalid = client.post("/upload", data={**fields,"file":(io.BytesIO(empty),"invalid.jpg")})
        assert invalid.status_code == 400
        assert all(value.encode() in invalid.data for value in fields.values())
        assert client.post("/upload", data={**fields,"file":(io.BytesIO(photo),"new.jpg")}).status_code == 302
        with app.app_context():
            saved = Member.query.one()
            same_id, old_name = saved.id, saved.image_path
        assert client.post(f"/client/{same_id}", data={**fields,"file":(io.BytesIO(photo),"replacement.jpg")}).status_code == 302
        with app.app_context():
            assert Member.query.one().id == same_id and Member.query.one().image_path != old_name
        assert not (photos / old_name).exists()
        blank=cv2.imencode(".jpg",np.zeros((480,640,3),np.uint8))[1].tobytes()
        assert client.post("/face/process_frame",data={"image":(io.BytesIO(blank),"blank.jpg")}).json["count"]==0

        video = tmp_path / "crossing.webm"
        copyfile(BASE.parent / "validation/synthetic-crossing.webm", video)
        cap = cv2.VideoCapture(str(video))
        assert cap.isOpened(), "Use an ASCII --basetemp on Windows for OpenCV video decoding."
        events=[];count=0
        try:
            while True:
                ok,frame=cap.read()
                if not ok:break
                count+=1
                encoded=cv2.imencode(".jpg",frame)[1].tobytes()
                response=client.post("/flow/process_flow_frame",data={"image":(io.BytesIO(encoded),"frame.jpg"),"stream_id":"video-test","frame_index":str(count)})
                assert response.status_code==200,response.json
                events.extend(response.json["events"])
        finally:
            cap.release()
        assert count==80
        assert response.json["left_to_right"]==1 and response.json["right_to_left"]==1
        assert len(events)==2
        assert client.get("/flow/records").status_code==200
        conflict=client.post("/flow/process_flow_frame",data={"image":(io.BytesIO(blank),"blank.jpg"),"stream_id":"other","frame_index":"1"})
        assert conflict.status_code==409
        assert client.post("/flow/stop_camera",data={"stream_id":"video-test"}).status_code==200
        settings=client.post("/flow/settings",json={"axis":"y","line_position":0.6})
        assert settings.status_code==200
        assert client.get("/flow/get_current_stats").json["axis"]=="y"
        assert client.post("/flow/reset_counters").json["left_to_right"]==0
        assert client.post("/logout").status_code==302
        assert client.get("/face/").status_code==302
    finally:
        with app.app_context():
            db.session.remove()
            db.engine.dispose()
