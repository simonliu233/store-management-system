"""Keep staff, candidate and summary credentials on the local server."""
import secrets
import threading
import time
from dataclasses import dataclass, field

from .central import CentralClient, CentralError
from .outbox import utc_now
from .pos_demo import parse_time


@dataclass
class Operator:
    token: str = field(repr=False)
    profile: dict
    grant: dict | None = field(default=None, repr=False)
    candidate: str | None = field(default=None, repr=False)
    candidate_request_id: str | None = None
    check: dict | None = field(default=None, repr=False)
    check_request_id: str | None = None
    capture_stream: str | None = None
    checked_at: float = field(default_factory=time.monotonic)
    central_available: bool = True
    disabled: bool = False
    lock: object = field(default_factory=threading.RLock, repr=False)

    def valid(self):
        return not self.disabled and parse_time(self.profile["expires_at"]) > utc_now()

    def clear_member(self):
        self.candidate_request_id = self.candidate = self.check = self.check_request_id = None


class Workbench:
    def __init__(self, outbox):
        self.outbox = outbox
        self.settings = outbox.settings
        self.client = CentralClient(self.settings, timeout=3)
        self.operators = {}
        self.lock = threading.Lock()

    def allowed_here(self, profile):
        return profile["role"] in {"employee", "store_manager"} and any(
            store["id"] == str(self.settings.store_id) for store in profile["stores"]
        )

    def verify_profile(self, operator, *, cache_seconds=0):
        with operator.lock:
            if not operator.valid():
                raise CentralError(401, "staff_auth_required")
            now = time.monotonic()
            if cache_seconds and now - operator.checked_at < cache_seconds:
                return operator.central_available
            operator.checked_at = now
            try:
                profile = self.client.call("GET", "/api/v1/me", token=operator.token, device=False)
                if not self.allowed_here(profile):
                    raise CentralError(403, "store_forbidden")
            except CentralError as exc:
                operator.central_available = False
                if exc.status in {401, 403}:
                    operator.disabled = True
                    operator.clear_member()
                    raise
                if exc.status == 0 or exc.status >= 500 or exc.status == 429:
                    return False
                raise
            operator.profile = profile
            operator.central_available = True
            return True

    def sign_in(self, username, password):
        auth = self.client.call("POST", "/api/v1/auth/login", {"username": username, "password": password}, device=False)
        token = auth["access_token"]
        profile = self.client.call("GET", "/api/v1/me", token=token, device=False)
        if not self.allowed_here(profile):
            self.client.call("POST", "/api/v1/auth/logout", token=token, device=False)
            raise CentralError(403, "store_forbidden")
        operator = Operator(token, profile)
        self.refresh_grant(operator)
        session_id = secrets.token_urlsafe(32)
        with self.lock:
            self.operators = {key: value for key, value in self.operators.items() if value.valid()}
            if len(self.operators) >= 128:
                raise CentralError(503, "too_many_local_sessions")
            self.operators[session_id] = operator
        return session_id

    def get(self, session_id):
        with self.lock:
            operator = self.operators.get(session_id)
            if operator and not operator.valid():
                self.operators.pop(session_id, None)
                return None
            return operator

    def sign_out(self, session_id):
        with self.lock:
            operator = self.operators.pop(session_id, None)
        if operator:
            try:
                self.client.call("POST", "/api/v1/auth/logout", token=operator.token, device=False)
            except CentralError:
                pass

    def refresh_grant(self, operator):
        try:
            operator.grant = self.client.call("POST", "/api/v1/devices/work-grant", token=operator.token)
        except CentralError as exc:
            if exc.status in {401, 403}:
                operator.grant = None
                operator.clear_member()
                raise
            if exc.status and exc.status < 500 and exc.status != 429:
                raise
        return operator.grant
