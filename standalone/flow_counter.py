"""Standalone camera, image and local traffic routes."""
import math

from flask import Blueprint, current_app, jsonify, render_template, request

from vision.flow import FrameWriteError, StreamBusy

flow_bp = Blueprint("flow", __name__)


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


@flow_bp.post("/process_flow_frame")
def process_flow_frame():
    try:
        stream_id = request.form.get("stream_id", "local")[:128]
        index = request.form.get("frame_index")
        index = int(index) if index else None
        live = request.form.get("source") == "camera"
        media_time = request.form.get("media_time", type=float)
        if media_time is not None and not math.isfinite(media_time):
            raise ValueError("影片時間無效。")
        return jsonify(get_counter().process_frame(decode_image(), stream_id, index, live=live, media_time=media_time))
    except FrameWriteError:
        return jsonify(error="SQLite 暫時無法寫入，正在重試這批越線紀錄。", retry_write=True), 503
    except StreamBusy as exc:
        return jsonify(error=str(exc)), 409
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        current_app.logger.exception("Person tracking failed")
        return jsonify(error="人流模型處理失敗，請查看本機終端的錯誤訊息。"), 503


@flow_bp.post("/settings")
def settings():
    try:
        cfg = request.get_json(silent=True)
        if not isinstance(cfg, dict):
            raise ValueError("請提供設定物件。")
        return jsonify(get_counter().configure(cfg))
    except FrameWriteError:
        return jsonify(error="尚有越線紀錄待寫入，請稍後再更改設定。"), 503
    except (ValueError, TypeError, KeyError) as exc:
        return jsonify(error=str(exc)), 400


@flow_bp.post("/reset_counters")
def reset_counters():
    counter = get_counter()
    with counter.lock:
        try:
            counter.flush_pending()
        except FrameWriteError:
            return jsonify(error="尚有越線紀錄待寫入，請稍後再重設。"), 503
        counter.db.reset_counts()
        counter.reset_tracks()
        return jsonify(counter.stats())


@flow_bp.post("/stop_camera")
def stop_camera():
    counter = get_counter()
    counter.release_stream(request.form.get("stream_id", "local")[:128])
    return jsonify(status="stopped", pending_write=counter.pending_frame is not None)


@flow_bp.get("/records")
def view_records():
    return render_template("vision_flow_records.html", records=get_counter().db.get_flow_records())
