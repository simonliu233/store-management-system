"""Open the local YOLO model and extract people and their crossing observations."""
import os

from .config import TRACKER_CONFIG, person_weights


def load_person_tracker(data_dir, *, connected):
    weights = person_weights(connected)
    if not weights.is_file():
        raise RuntimeError(f"Person detection model is missing: {weights}")
    os.environ.setdefault("YOLO_AUTOINSTALL", "false")
    os.environ.setdefault("YOLO_CONFIG_DIR", str(data_dir / "ultralytics"))
    from ultralytics import YOLO, settings
    from ultralytics.hub.utils import events

    settings.update({"sync": False, "hub": False})
    events.enabled = False
    return YOLO(str(weights))


def track_people(model, frame, device):
    result = model.track(frame, persist=True, classes=[0], verbose=False, conf=0.1, iou=0.5,
                         imgsz=640, tracker=str(TRACKER_CONFIG), device=device)[0]
    observations, boxes = [], []
    if result.boxes is None or result.boxes.id is None:
        return observations, boxes

    height, width = frame.shape[:2]
    coordinates = result.boxes.xyxy.cpu().numpy()
    identities = result.boxes.id.int().cpu().tolist()
    scores = result.boxes.conf.cpu().tolist()
    for xyxy, identity, score in zip(coordinates, identities, scores):
        x1, y1, x2, y2 = map(float, xyxy)
        x1, x2 = max(0.0, x1), min(float(width), x2)
        y1, y2 = max(0.0, y1), min(float(height), y2)
        observations.append((identity, (x1 + x2) / (2 * width), y2 / height))
        boxes.append({"id": identity, "x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1,
                      "confidence": float(score)})
    return observations, boxes
