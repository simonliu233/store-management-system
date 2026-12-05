"""Connected store workbench. The browser uses only its loopback server."""
import os
import sqlite3
from datetime import date
from uuid import UUID

from flask import Blueprint, abort, current_app, g, jsonify, redirect, render_template, request, session, url_for

from .central import CentralError
from .outbox import utc_now
from .pos_demo import KINDS, parse_time, stage

store_bp = Blueprint("store", __name__)
CAMERA_ENDPOINTS = {
    "flow.index", "flow.view_records", "flow.get_current_stats", "flow.process_flow_frame", "flow.settings",
    "flow.reset_counters", "flow.stop_camera", "flow.start_camera", "flow.camera_preview",
}
MESSAGES = {
    "invalid_credentials": "帳號或密碼不正確。",
    "staff_auth_required": "員工會話已失效，請重新登入。",
    "store_forbidden": "此帳戶沒有這家門店的工作台權限。",
    "member_device_forbidden": "此帳戶或裝置沒有會員服務權限。",
    "candidate_invalid": "候選已失效，請用會員碼重新確認。",
    "member_code_invalid": "無法確認會員碼。請會員核對後再試。",
    "member_check_invalid": "會員確認已失效，請重新核對。",
    "code_reissue_forbidden": "請由店長核實身分並重發會員碼。",
    "code_reissue_unavailable": "資料不符或重試已失效，請重新核實身分。",
    "member_number_exists": "這個會員編號已存在。如未能領取會員碼，請店長當面核實後重發。",
    "invalid_request": "請檢查輸入資料格式。",
    "rate_limited": "操作太頻密，請稍候再試。",
    "employee_today_only": "店員只可以查看門店當日資料。",
    "attendance_device_forbidden": "請使用本店已登記的裝置打卡。",
}


def workbench():
    return current_app.extensions["store_workbench"]


def guard():
    endpoint = request.endpoint or ""
    if endpoint in {"health", "static", "vision.static", "store.sign_in"}:
        return None
    if endpoint == "home_page":
        return redirect(url_for("store.home"))
    if not endpoint.startswith("store.") and endpoint not in CAMERA_ENDPOINTS:
        abort(404)
    g.operator = workbench().get(session.get("store_session"))
    if not g.operator:
        if request.method == "GET" and request.accept_mimetypes.best != "application/json":
            return redirect(url_for("store.sign_in"))
        return jsonify(error="請先登入這家門店的中央帳戶。"), 401
    if endpoint not in CAMERA_ENDPOINTS:
        return None

    previewing = endpoint == "flow.camera_preview"
    fields = request.args if previewing else request.form
    stream = fields.get("stream_id", "local")[:128]
    owns_stream = bool(g.operator.capture_stream and g.operator.capture_stream == stream)
    counter = current_app.extensions["flow_counter"]
    processing = endpoint == "flow.process_flow_frame"
    if not owns_stream and (previewing or endpoint == "flow.stop_camera" or (processing and not counter.edge.demo_frames)):
        abort(403)
    if endpoint == "flow.stop_camera":
        return None
    collecting = processing and owns_stream and counter.stream_id == stream
    try:
        online = workbench().verify_profile(g.operator, cache_seconds=5 if collecting or previewing else 0)
    except CentralError as exc:
        if exc.status in {401, 403} and g.operator.capture_stream:
            counter.release_stream(g.operator.capture_stream)
        return central_problem(exc)
    if g.operator.profile["role"] != "store_manager":
        if g.operator.capture_stream:
            counter.release_stream(g.operator.capture_stream)
        abort(403)
    if not online and not collecting:
        return jsonify(error="中央暫未連線，已啟動的裝置會繼續保存事件。"), 503
    g.camera_collect_only = not online
    return None


def central(method, path, body=None, *, device=True):
    return workbench().client.call(method, "/api/v1/" + path, body, token=g.operator.token, device=device)


def member_operator():
    if not g.operator.profile["member_service"]:
        raise CentralError(403, "member_device_forbidden")
    return g.operator


@store_bp.errorhandler(CentralError)
def central_problem(exc):
    status = exc.status if 400 <= exc.status < 500 else 503
    fallback = "中央服務暫不能完成操作。" if status == 503 else "中央服務拒絕了這次操作。"
    return jsonify(error=MESSAGES.get(exc.code, fallback)), status


@store_bp.errorhandler(ValueError)
def invalid_input(exc):
    return jsonify(error=str(exc)), 422


@store_bp.errorhandler(sqlite3.Error)
def database_problem(_exc):
    return jsonify(error="無法寫入本機紀錄，請稍後重試。"), 503


def body_object():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise ValueError("請提供有效的表單資料。")
    return payload


@store_bp.route("/sign-in", methods=["GET", "POST"])
def sign_in():
    error = None
    if request.method == "POST":
        try:
            local_id = workbench().sign_in(request.form.get("username", ""), request.form.get("password", ""))
        except CentralError as exc:
            error = MESSAGES.get(exc.code, "中央服務暫不能登入。")
        else:
            workbench().sign_out(session.get("store_session"))
            session.clear()
            session["store_session"] = local_id
            return redirect(url_for("store.home"))
    return render_template("store_login.html", error=error, device=workbench().settings)


@store_bp.get("/")
def home():
    return render_template("store_workbench.html", device=workbench().settings,
                           operator=g.operator.profile, diagnostics=diagnostics_enabled())


@store_bp.post("/sign-out")
def sign_out():
    if g.operator.capture_stream:
        current_app.extensions["flow_counter"].release_stream(g.operator.capture_stream)
    workbench().sign_out(session.get("store_session"))
    session.clear()
    return redirect(url_for("store.sign_in"))


@store_bp.get("/operations")
def operations():
    store_id = workbench().settings.store_id
    day = request.args.get("date")
    suffix = ""
    if day:
        try:
            suffix = "?from=" + date.fromisoformat(day).isoformat()
        except ValueError:
            raise ValueError("請選取有效的營業日。") from None
    traffic = central("GET", f"stores/{store_id}/footfall" + suffix, device=False)
    cash = central("GET", f"stores/{store_id}/revenue" + suffix, device=False)
    return jsonify(traffic=traffic, revenue=cash)


@store_bp.route("/attendance", methods=["GET", "POST"])
def attendance():
    recording = request.method == "POST"
    prefix = f"stores/{workbench().settings.store_id}/attendance/me"
    return jsonify(central(request.method, prefix, {} if recording else None, device=recording))


@store_bp.get("/queue")
def queue():
    outbox = workbench().outbox
    issues = []
    online = workbench().verify_profile(g.operator)
    manager = online and g.operator.profile["role"] == "store_manager"
    if manager:
        with outbox.connection() as db:
            issues = [dict(row) for row in db.execute("""SELECT occurred_at, event_type, last_error
                FROM outbox_events WHERE state = 'quarantined' ORDER BY occurred_at DESC LIMIT 30""")]
    state = outbox.state()
    last = state.get("last_heartbeat_at")
    fresh = last and 0 <= (utc_now() - parse_time(last)).total_seconds() <= 90
    health = "online" if fresh else "offline"
    if state.get("sync_state") == "auth_paused":
        health = "auth_paused"
    counts, oldest = outbox.queue_stats(today_only=not manager)
    return jsonify(counts=counts, issues=issues, central_available=online, sync_state=health,
                   oldest_pending_at=oldest, last_heartbeat_at=last)


@store_bp.post("/members")
def create():
    member_operator()
    return jsonify(central("POST", "members", body_object())), 201


@store_bp.post("/members/reissue-code")
def reissue_member_code():
    member_operator()
    return jsonify(central("POST", "members/reissue-code", body_object()))


@store_bp.post("/face/enroll")
def enroll():
    from edge.flow_counter import decode_image
    from .member_service import face_sample
    operator = member_operator()
    if request.form.get("consent") != "yes":
        raise ValueError("需先取得會員本人同意。")
    member_id = UUID(request.form.get("member_id", ""))
    body = {**face_sample(decode_image()), "member_code": request.form.get("member_code"),
            "consent_version": "1", "consent_given": True}
    with operator.lock:
        result = central("PUT", f"members/{member_id}/face-template", body)
        operator.clear_member()
    return jsonify(result)


@store_bp.post("/face/revoke")
def revoke():
    operator = member_operator()
    payload = body_object()
    member_id = UUID(str(payload.get("member_id")))
    with operator.lock:
        result = central("DELETE", f"members/{member_id}/face-template", {"member_code": payload.get("member_code")})
        operator.clear_member()
    return jsonify(result)


@store_bp.post("/face/match")
def match():
    from edge.flow_counter import decode_image
    from .member_service import face_sample
    operator = member_operator()
    with operator.lock:
        operator.clear_member()
        result = central("POST", "member-recognition/matches", face_sample(decode_image()))
        operator.candidate_request_id = request.form.get("candidate_request_id")
        operator.candidate = result.pop("candidate_token", None)
    return jsonify(result)


@store_bp.post("/member-check")
def confirm():
    operator = member_operator()
    payload = body_object()
    request_id = str(UUID(str(payload.get("check_request_id"))))
    with operator.lock:
        if not operator.check or operator.check_request_id != request_id:
            candidate = operator.candidate if operator.candidate_request_id == payload.get("candidate_request_id") else None
            operator.clear_member()
            fields = {"member_code": payload.get("member_code"), "check_request_id": request_id}
            if payload.get("use_candidate") is True:
                if not candidate:
                    raise CentralError(403, "candidate_invalid")
                fields["candidate_token"] = candidate
            operator.check = central("POST", "member-checks", fields)
            operator.check_request_id, operator.candidate = request_id, None
        check = operator.check
        workbench().outbox.queue_visit(check)
        summary = central("GET", f"member-checks/{check['member_check_id']}/summary")
    return jsonify(summary=summary, expires_at=check["expires_at"], member_id=check["member_id"],
                   check_request_id=request_id)


@store_bp.post("/member-clear")
def clear():
    fields = request.get_json(silent=True) if request.is_json else request.form
    ref = fields.get("check_request_id") if fields is not None and hasattr(fields, "get") else None
    with g.operator.lock:
        if ref and ref in (g.operator.check_request_id, g.operator.candidate_request_id):
            g.operator.clear_member()
    return jsonify(status="cleared")


@store_bp.get("/pos-rejections")
def pos_rejections():
    settings = workbench().settings
    offset = max(0, request.args.get("offset", 0, type=int))
    result = central("GET", f"stores/{settings.store_id}/changes?rejected_device={settings.id}&limit=10&offset={offset}",
                     device=False)
    with workbench().outbox.connection() as db:
        for row in result["rows"]:
            row["can_correct"] = bool(db.execute("SELECT 1 FROM pos_drafts WHERE submitted_by=? AND event_id=?",
                                      (g.operator.profile["username"], row["id"])).fetchone())
    return jsonify(result)


@store_bp.post("/pos")
def pos():
    operator = g.operator
    details = body_object()
    with operator.lock:
        grant = operator.grant
        if not grant or (parse_time(grant["expires_at"]) - utc_now()).total_seconds() < 90:
            grant = workbench().refresh_grant(operator)
        actor = operator.profile["username"]
        kind = details.get("kind")
        if not isinstance(kind, str):
            raise ValueError("請核對單據類型。")
        ref = details.get({"refund": "refund", "return": "return_no"}.get(kind, "order"))
        if not isinstance(ref, str):
            raise ValueError("請核對單據編號。")
        outbox = workbench().outbox
        with outbox.connection() as db:
            sent = db.execute("""SELECT d.event_id, e.state FROM pos_drafts d JOIN outbox_events e USING(event_id)
                WHERE kind=? AND reference=? AND submitted_by=?""", (KINDS.get(kind), ref, actor)).fetchone()
        reviewed = None
        if sent and sent["state"] == "acked":
            reviewed = central("GET", f"stores/{workbench().settings.store_id}/changes/{sent['event_id']}", device=False)
        elif sent and sent["state"] == "quarantined":
            raise ValueError("這筆申請已隔離，請店長查看隔離事件。")
        if "replaces" in details and details["replaces"] is not None:
            details["replaces"] = str(UUID(str(details["replaces"])))
        result = stage(outbox, actor, grant, operator.check, details,
                       current_check_request=operator.check_request_id, reviewed=reviewed)
        operator.clear_member()
    return jsonify(result), 202


def diagnostics_enabled():
    return os.getenv("FACE_APP_DIAGNOSTICS") == "1" and g.operator.profile["role"] == "store_manager"


@store_bp.post("/diagnostics")
def diagnostics():
    if not diagnostics_enabled():
        abort(404)
    if not workbench().verify_profile(g.operator) or not diagnostics_enabled():
        abort(403)
    from edge.flow_counter import decode_image
    from vision.age_gender_emotion_predictor import AgeGenderEmotionPredictor
    from vision.face_encoding import locate_faces
    frame = decode_image()
    _, locations, scale = locate_faces(frame)
    if len(locations) != 1:
        raise ValueError("請選擇一張只有一人的影像。")
    top, right, bottom, left = [round(value / scale) for value in locations[0]]
    age, gender, emotion = AgeGenderEmotionPredictor().predict(frame[top:bottom, left:right])
    return jsonify(age=age, gender=gender, emotion=emotion)
