"""Locate and encode faces using the shared dlib HOG setup."""
import numpy as np


def locate_faces(frame):
    import cv2
    import face_recognition

    height, width = frame.shape[:2]
    scale = min(1.0, 800 / width)
    if scale < 1.0:
        frame = cv2.resize(frame, (max(1, int(width * scale)), max(1, int(height * scale))))
    rgb = np.ascontiguousarray(frame[:, :, ::-1])
    locations = face_recognition.face_locations(rgb, number_of_times_to_upsample=1, model="hog")
    return rgb, locations, scale


def frame_features(frame):
    import face_recognition
    rgb, locations, scale = locate_faces(frame)
    return locations, face_recognition.face_encodings(rgb, known_face_locations=locations), scale


