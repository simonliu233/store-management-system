"""Paths of the shared models and tracker configuration."""
import os
from pathlib import Path

VISION_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = VISION_DIR.parent
MODEL_DIR = Path(os.environ.get("FT_MODEL_DIR", PROJECT_ROOT / ".local" / "models")).expanduser().resolve()
TRACKER_CONFIG = VISION_DIR / "bytetrack-local.yaml"
FACE_MODELS = (
    "age_deploy.prototxt", "age_net.caffemodel", "gender_deploy.prototxt",
    "gender_net.caffemodel", "emotion_model.hdf5",
)


def person_weights(connected):
    key = "OPS_YOLO_MODEL" if connected else "FACE_APP_YOLO_MODEL"
    return Path(os.environ.get(key) or os.environ.get("FT_YOLO_MODEL") or
                MODEL_DIR / "yolov8n.pt").expanduser().resolve()
