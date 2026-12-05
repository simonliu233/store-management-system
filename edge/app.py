"""Loopback workbench for one provisioned store device."""
from io import BytesIO

from flask import Flask, Request, abort, jsonify, redirect, request, url_for
from flask_wtf import CSRFProtect

from vision.flow import FlowCounter
from vision.web import camera_web

from .flow_counter import flow_bp
from .src.config import secret_key
from .src.multistore.config import configured_device
from .src.multistore.routes import guard, store_bp
from .src.multistore.workbench import Workbench
from .src.traffic_storage import TrafficStorage


class PhotoRequest(Request):
    def _get_file_stream(self, total_content_length, content_type, filename=None, content_length=None):
        return BytesIO()


def create_app(test_config=None):
    app = Flask(__name__)
    app.request_class = PhotoRequest
    app.config.update(
        MAX_CONTENT_LENGTH=6 * 1024**2,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
    )
    app.config.update(test_config or {})
    device = app.config.get("EDGE_DEVICE") or configured_device()
    app.config["EDGE_DEVICE"] = device
    app.config["SESSION_COOKIE_NAME"] = "store_ops_" + device.id.hex[:12]
    if not app.secret_key:
        app.secret_key = secret_key(device.data_dir)

    traffic = TrafficStorage(device)
    app.extensions["flow_counter"] = FlowCounter(traffic)
    app.extensions["store_workbench"] = Workbench(traffic.outbox)

    @app.before_request
    def loopback_host():
        if request.host.partition(":")[0] not in {"127.0.0.1", "localhost"}:
            abort(403)

    CSRFProtect(app)
    app.before_request(guard)

    @app.after_request
    def security_headers(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": (
                "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; "
                "object-src 'none'; img-src 'self' blob: data:; media-src 'self' blob:"
            ),
        })
        return response

    @app.get("/")
    def home_page():
        return redirect(url_for("store.home"))

    @app.get("/healthz")
    def health():
        return jsonify(status="ok")

    app.register_blueprint(store_bp, url_prefix="/store")
    app.register_blueprint(flow_bp, url_prefix="/flow")
    app.register_blueprint(camera_web)
    return app
