"""HTTP client with a fixed origin and no credential-bearing redirects."""
import json
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class CentralError(Exception):
    def __init__(self, status=0, code="central_unavailable", retry_after=None):
        super().__init__(code)
        self.status, self.code, self.retry_after = status, code, retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class CentralClient:
    def __init__(self, settings, timeout=5):
        self.settings = settings
        self.timeout = timeout
        self.http = build_opener(ProxyHandler({}), NoRedirect())

    def call(self, method, path, body=None, *, token=None, device=True):
        if not path.startswith("/api/v1/") or path.startswith("//"):
            raise ValueError("Invalid central API path")
        headers = {"Accept": "application/json"}
        if device:
            headers.update(self.settings.headers())
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            data = json.dumps(body, allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(self.settings.central_url + path, data=data, method=method, headers=headers)
        try:
            with self.http.open(request, timeout=self.timeout) as result:
                payload = json.loads(result.read(2 * 1024 * 1024))
                if not isinstance(payload, dict):
                    raise ValueError("Invalid response")
                return payload
        except HTTPError as exc:
            try:
                code = json.loads(exc.read(4096)).get("error", "central_request_failed")
            except (ValueError, AttributeError):
                code = "central_request_failed"
            finally:
                exc.close()
            status = exc.code
            raise CentralError(status, code if isinstance(code, str) else "central_request_failed",
                               exc.headers.get("Retry-After")) from None
        except (URLError, OSError, ValueError):
            raise CentralError() from None
