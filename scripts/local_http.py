"""Requests for the loopback-only demo and load checks."""
import json
from urllib.request import Request, urlopen


def client(port, path, body=None, headers=None, *, method=None):
    values = {"Content-Type": "application/json", **(headers or {})}
    request = Request(f"http://127.0.0.1:{port}/api/v1" + path,
                      data=json.dumps(body).encode() if body is not None else None, headers=values, method=method)
    with urlopen(request, timeout=10) as response:
        return json.load(response)
