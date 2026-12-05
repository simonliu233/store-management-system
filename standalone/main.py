"""Face recognition blueprint for the local application."""
import threading
import time
from pathlib import Path
import cv2
from flask import Blueprint, current_app, jsonify, render_template, request
from flask_login import current_user
from .flow_counter import decode_image
from .src.config import PHOTO_DIR
from .src.face_recognizer import FaceRecognizer
from vision.face_encoding import locate_faces
from vision.age_gender_emotion_predictor import AgeGenderEmotionPredictor

face_bp = Blueprint("face", __name__)

def overlap(a, b):
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    area = max(0, min(ax+aw, bx+bw)-max(ax, bx)) * max(0, min(ay+ah, by+bh)-max(ay, by))
    return area / max(1, aw*ah + bw*bh - area)


def reusable_face(previous, detections, box, gray, quality, now):
    matches = [old for old in previous if overlap(box, old["box"]) >= 0.35]
    if len(matches) != 1:
        return None
    old = matches[0]
    if sum(overlap(other, old["box"]) >= 0.35 for _, other in detections) != 1:
        return None
    if now - old["at"] >= 3 or quality > old["quality"] * 1.4 + 8:
        return None
    if cv2.absdiff(gray, old["gray"]).mean() >= 18:
        return None
    return old


class FaceService:
    def __init__(self, database, photo_dir=PHOTO_DIR, cache_file=None):
        self.database = database
        self.photo_dir = photo_dir
        self.cache_file = cache_file
        if cache_file:
            Path(cache_file).with_suffix(".tmp").unlink(missing_ok=True)
            Path(cache_file).unlink(missing_ok=True)  # Retire the old machine-wide biometric cache.
        self.recognizer = None
        self.predictor = None
        self.lock = threading.RLock()
        self.previous = []
        self.stream = None
        self.index = None
        self.frame_shape = None

    def invalidate_gallery(self):
        with self.lock:
            self.previous = []
            self.recognizer = None

    def process(self, frame, labels, stream=None, index=None, *, owner_id):
        with self.lock:
            if self.recognizer is None:
                self.recognizer = FaceRecognizer(cache_file=self.cache_file, persist=False)
            if self.predictor is None:
                self.predictor = AgeGenderEmotionPredictor()
            changed = self.recognizer.load_known_faces(self.photo_dir, labels())
            continuous = (stream and stream == self.stream and index is not None and self.index is not None
                          and index == self.index + 1 and frame.shape == self.frame_shape and not changed)
            previous = self.previous if continuous else []
            self.previous = []
            self.stream, self.index, self.frame_shape = stream, index, frame.shape
            height, width = frame.shape[:2]
            rgb, locations, scale = locate_faces(frame)
            detections = []
            for location in locations:
                top, right, bottom, left = (round(v / scale) for v in location)
                top, left, bottom, right = max(0, top), max(0, left), min(bottom, height), min(right, width)
                if bottom > top and right > left:
                    detections.append((location, (left, top, right-left, bottom-top)))
            faces = []
            now = time.monotonic()
            for location, box in detections:
                x, y, w, h = box
                crop = frame[y:y+h, x:x+w]
                gray = cv2.cvtColor(cv2.resize(crop, (40, 40)), cv2.COLOR_BGR2GRAY)
                quality = cv2.Laplacian(gray, cv2.CV_32F).var()
                old = reusable_face(previous, detections, box, gray, quality, now)
                if old:
                    self.previous.append({**old, "box": box})
                    faces.append({**old["face"], "x": x, "y": y, "w": w, "h": h})
                    continue
                encodings = self.recognizer.backend.face_encodings(rgb, known_face_locations=[location])
                if not encodings:
                    continue
                identity, score = self.recognizer.identify(encodings[0])
                person_id, name = identity if isinstance(identity, tuple) else (None, identity)
                age, gender, emotion = self.predictor.predict(crop)
                self.database.add_record(name, emotion, score, owner_id=owner_id, person_id=person_id)
                face = {"name": name, "similarity": score, "confidence": score, "age": age,
                        "gender": gender, "emotion": emotion, "x": x, "y": y, "w": w, "h": h}
                faces.append(face)
                self.previous.append({"box": box, "gray": gray, "quality": quality,
                                      "at": now, "face": face})
            return {"faces": faces, "count": len(faces),
                    "gallery_size": len(self.recognizer.known_face_names),
                    "gallery_warnings": self.recognizer.warnings,
                    "emotion_available": bool(self.predictor.emotion_model)}

@face_bp.get("/")
def index():
    return render_template("detect.html")

@face_bp.post("/process_frame")
def process_frame():
    try:
        frame = decode_image()
        labels = current_app.extensions["face_labels"]
        stream_id = request.form.get("stream_id", "")[:128]
        stream = (current_user.get_id(), stream_id) if stream_id else None
        index = request.form.get("frame_index", type=int)
        return jsonify(current_app.extensions["face_service"].process(frame, labels, stream, index, owner_id=current_user.id))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        current_app.logger.exception("Face recognition failed")
        return jsonify(error="人臉模型處理失敗，請查看本機終端的錯誤訊息。"), 503

@face_bp.get("/records")
def view_records():
    return render_template("records.html", records=current_app.extensions["analytics"].get_records(owner_id=current_user.id))
