"""Store traffic and image routes, with server-side capture on real devices."""
import io
import math
import sqlite3

from flask import Blueprint, Response, abort, current_app, g, jsonify, render_template, request

from vision.camera_feed import CameraUnavailable
from vision.flow import FrameWriteError, StreamBusy

flow_bp = Blueprint("flow", __name__)
FRAME_WRITE_FAILED = "SQLite 暫時無法寫入，正在重試這批越線紀錄。"


def get_counter():
    return current_app.extensions["flow_counter"]

def decode_image():
    import cv2
    import numpy as np
    if "image" not in request.files:
        raise ValueError("請提供 image 圖片欄位。")
    data = request.files["image"].read()
    if not data:
        raise ValueError("圖片不能為空。")
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG")) as header:
            width, height = header.size
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("請選擇有效且大小合適的 JPEG 或 PNG 圖片。") from exc
    if not width or not height or width * height > 4096 * 4096:
        raise ValueError("圖片過大，請使用 1920×1080 或更小的影格。")
    frame = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if frame is None:
        raise ValueError("無法解碼圖片。")
    if frame.shape[0] * frame.shape[1] > 4096 * 4096:
        raise ValueError("圖片過大，請使用 1920×1080 或更小的影格。")
    return frame

@flow_bp.get("/")
def index():
    return render_template("flow_counter.html")

@flow_bp.get("/get_current_stats")
def get_current_stats():
    return jsonify(get_counter().stats())

@flow_bp.post("/start_camera")
def start_camera():
    counter = get_counter()
    if counter.edge.demo_frames:
        abort(404)
    stream_id = request.form.get("stream_id", "")[:128]
    if not stream_id:
        return jsonify(error="請提供攝影機工作階段。"), 400
    try:
        counter.start_camera(stream_id)
    except StreamBusy as exc:
        return jsonify(error=str(exc)), 409
    except FrameWriteError:
        return jsonify(error=FRAME_WRITE_FAILED, retry_write=True), 503
    g.operator.capture_stream = stream_id
    return jsonify(status="started")


@flow_bp.get("/camera_preview")
def camera_preview():
    import cv2

    counter = get_counter()
    if counter.edge.demo_frames:
        abort(404)
    try:
        frame = counter.latest_camera_frame(request.args.get("stream_id", "")[:128])
    except CameraUnavailable as exc:
        return jsonify(error=str(exc)), 503
    if frame is None or str(frame.sequence) == request.args.get("after"):
        return "", 204
    ok, image = cv2.imencode(".jpg", frame.image, (cv2.IMWRITE_JPEG_QUALITY, 78))
    if not ok:
        return jsonify(error="暫時無法讀取攝影機畫面。"), 503
    return Response(image.tobytes(), mimetype="image/jpeg",
                    headers={"X-Frame-Sequence": str(frame.sequence)})


def tracking_error(counter, message):
    try:
        counter.db.outbox.set_state("camera_state", "error")
    except sqlite3.Error:
        pass
    return jsonify(error=message), 503


@flow_bp.post("/process_flow_frame")
def process_flow_frame():
    counter = get_counter()
    try:
        stream_id = request.form.get("stream_id", "local")[:128]
        index = request.form.get("frame_index")
        index = int(index) if index else None
        if not counter.edge.demo_frames:
            if request.files:
                return jsonify(error="門店計數使用已配置的本機攝影機。"), 403
            result = counter.process_camera(stream_id, index)
        else:
            live = request.form.get("source") == "camera"
            media_time = request.form.get("media_time", type=float)
            if media_time is not None and not math.isfinite(media_time):
                raise ValueError("影片時間無效。")
            result = counter.process_frame(decode_image(), stream_id, index, live=live, media_time=media_time)
            g.operator.capture_stream = stream_id
        if g.camera_collect_only:
            return jsonify(collection_only=True)
        return jsonify(result)
    except FrameWriteError:
        return jsonify(error=FRAME_WRITE_FAILED, retry_write=True), 503
    except CameraUnavailable as exc:
        return tracking_error(counter, str(exc))
    except StreamBusy as exc:
        return jsonify(error=str(exc)), 409
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        current_app.logger.exception("Person tracking failed")
        return tracking_error(counter, "人流模型處理失敗，請查看本機終端的錯誤訊息。")

@flow_bp.post("/settings")
def settings():
    try:
        cfg = request.get_json(silent=True)
        if not isinstance(cfg, dict):
            raise ValueError("請提供設定物件。")
        return jsonify(get_counter().configure(cfg))
    except FrameWriteError:
        return jsonify(error=FRAME_WRITE_FAILED), 503
    except (ValueError, TypeError, KeyError) as exc:
        return jsonify(error=str(exc)), 400

@flow_bp.post("/reset_counters")
def reset_counters():
    counter = get_counter()
    with counter.lock:
        try:
            counter.flush_pending()
        except FrameWriteError:
            return jsonify(error=FRAME_WRITE_FAILED), 503
        counter.reset_tracks()
        return jsonify(counter.stats())

@flow_bp.post("/stop_camera")
def stop_camera():
    counter = get_counter()
    counter.release_stream(request.form.get("stream_id", "local")[:128])
    g.operator.capture_stream = None
    return jsonify(status="stopped", pending_write=counter.pending_frame is not None)


@flow_bp.get("/records")
def view_records():
    return render_template("vision_flow_records.html", records=get_counter().db.get_flow_records())
