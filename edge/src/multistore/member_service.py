"""Only an in-memory face vector crosses the store boundary."""
from vision.face_encoding import frame_features

MODEL = "dlib-128-v1"


def face_sample(frame):
    locations, features, _ = frame_features(frame)
    if not locations:
        raise ValueError("未偵測到人臉。可以改用會員碼。")
    if len(locations) != 1 or len(features) != 1:
        raise ValueError("請只保留一張清楚的人臉，或改用會員碼。")
    return {"model_version": MODEL, "embedding": features[0].tolist()}
