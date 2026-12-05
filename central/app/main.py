import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from . import auth, closing_routes, dashboard, ingestion, members, registration
from .closing_jobs import report_jobs
from .db import check_runtime, engine_from_env
from .errors import DomainError
from .face_crypto import TemplateKeys

MAX_BODY = 256 * 1024


class LimitBody:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH", "DELETE"}:
            return await self.app(scope, receive, send)
        body = bytearray()
        more = True
        while more:
            part = await receive()
            if part["type"] == "http.disconnect":
                return
            chunk = part.get("body", b"")
            if len(body) + len(chunk) > MAX_BODY:
                return await JSONResponse({"error": "body_too_large"}, status_code=413)(scope, receive, send)
            body.extend(chunk)
            more = part.get("more_body", False)

        async def replay():
            nonlocal body
            if body is None:
                return await receive()
            result, body = bytes(body), None
            return {"type": "http.request", "body": result, "more_body": False}

        await self.app(scope, replay, send)


def create_app(*, engine=None, keys=None, local_http=None, hosts=None, schedule_reports=None):
    owned_engine = engine is None
    if schedule_reports is None:
        schedule_reports = owned_engine
    engine = engine_from_env() if engine is None else engine
    keys = TemplateKeys.from_env() if keys is None else keys
    local_http = (os.getenv("FT_INSECURE_LOCAL") == "1") if local_http is None else local_http
    hosts = hosts or os.getenv("FT_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
    hosts = [host.strip() for host in hosts if host.strip()]
    if local_http and set(hosts) - {"localhost", "127.0.0.1", "[::1]", "testserver"}:
        raise ValueError("Local HTTP is restricted to loopback hosts.")

    @asynccontextmanager
    async def lifespan(application):
        check_runtime(engine)
        try:
            if schedule_reports:
                async with report_jobs(application):
                    yield
            else:
                yield
        finally:
            if owned_engine:
                engine.dispose()

    app = FastAPI(title="店鋪管理系統", lifespan=lifespan, docs_url=None, redoc_url=None,
                  openapi_url="/openapi.json" if local_http else None)
    app.state.engine = engine
    app.state.keys = keys
    app.state.local_http = local_http
    app.add_middleware(LimitBody)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.middleware("http")
    async def browser_security(request: Request, call_next):
        if not local_http and request.url.scheme != "https" and request.url.path not in {"/healthz", "/readyz"}:
            response = JSONResponse({"error": "https_required"}, status_code=400)
        elif (request.method not in {"GET", "HEAD", "OPTIONS"} and any(cookie in request.cookies for cookie in auth.SESSION_COOKIES)
              and not auth.is_ui_request(request)):
            response = JSONResponse({"error": "csrf_rejected"}, status_code=403)
        else:
            response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'; object-src 'none'")
        if not local_http and request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(DomainError)
    async def domain_error(_, exc):
        headers = {401: {"WWW-Authenticate": "Bearer"}, 429: {"Retry-After": "60"}}.get(exc.status)
        return JSONResponse({"error": exc.code}, status_code=exc.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_, __):
        return JSONResponse({"error": "invalid_request"}, status_code=422)

    @app.exception_handler(SQLAlchemyError)
    async def database_error(_, __):
        return JSONResponse({"error": "database_unavailable"}, status_code=503)

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.get("/readyz")
    def ready():
        try:
            check_runtime(engine)
        except (SQLAlchemyError, RuntimeError):
            raise DomainError("database_not_ready", 503) from None
        return {"status": "ready"}

    for routes in (auth.router, ingestion.router, members.router, dashboard.router, closing_routes.router,
                   registration.router, dashboard.pages):
        app.include_router(routes)
    app.mount("/assets", StaticFiles(directory=Path(__file__).resolve().parent / "static"), name="assets")
    return app
