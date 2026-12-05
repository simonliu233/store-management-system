"""Evaluate the single-camera identification threshold on independently labeled photos."""
import argparse
import csv
import hashlib
from pathlib import Path

import cv2
import numpy as np

from vision.face_encoding import frame_features
from standalone.src.face_recognizer import match_encoding


def evaluate(manifest, thresholds):
    import face_recognition

    gallery, names = [], []
    probes, seen = [], set()
    with manifest.open(encoding="utf-8-sig", newline="") as source:
        for number, row in enumerate(csv.DictReader(source), 2):
            kind, label = row["split"].strip(), row["identity"].strip()
            if kind not in {"gallery", "probe"} or not label or (kind == "gallery" and label == "Unknown"):
                raise ValueError(f"Invalid split or identity on line {number}")
            path = manifest.parent / row["image"]
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).digest()
            if digest in seen:
                raise ValueError(f"Duplicate photo on line {number}")
            seen.add(digest)
            image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError(f"Unreadable image on line {number}")
            if kind == "probe":
                _, encodings, _ = frame_features(image)
                probes.append((label, encodings[0] if len(encodings) == 1 else None))
                continue
            rgb = np.ascontiguousarray(image[:, :, ::-1])
            locations = face_recognition.face_locations(rgb, model="hog")
            encodings = face_recognition.face_encodings(rgb, known_face_locations=locations)
            if len(encodings) != 1:
                raise ValueError(f"Gallery photo must have one face on line {number}")
            gallery.append(encodings[0])
            names.append(label)

    known = sum(label != "Unknown" for label, _ in probes)
    unknown = len(probes) - known
    if not known or not unknown or not names:
        raise ValueError("Include a gallery and both enrolled and Unknown probe photos")
    if any(label != "Unknown" and label not in names for label, _ in probes):
        raise ValueError("Every enrolled probe identity must have a gallery entry")

    print(f"enrolled probes={known}, unknown probes={unknown}, probes without exactly one face={sum(e is None for _, e in probes)}")
    for threshold in thresholds:
        rejected = wrong_identity = false_accept = 0
        for label, encoding in probes:
            name = match_encoding(face_recognition, gallery, names, encoding, threshold)[0] if encoding is not None else "Unknown"
            if label == "Unknown":
                false_accept += name != "Unknown"
            elif name == "Unknown":
                rejected += 1
            else:
                wrong_identity += name != label
        print(f"threshold={threshold:.3f}  false accept={false_accept}/{unknown} ({false_accept/unknown:.1%})  "
              f"false reject={rejected}/{known} ({rejected/known:.1%})  "
              f"wrong identity={wrong_identity}/{known} ({wrong_identity/known:.1%})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="CSV with split,identity,image columns")
    parser.add_argument("--thresholds", nargs="+", type=float, default=[0.48])
    args = parser.parse_args()
    if any(not 0 < value <= 1 for value in args.thresholds):
        parser.error("thresholds must be greater than zero and at most one")
    try:
        evaluate(args.manifest, args.thresholds)
    except (KeyError, OSError, ValueError) as exc:
        parser.exit(2, f"{exc}\n")
