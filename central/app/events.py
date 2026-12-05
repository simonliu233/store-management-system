"""Canonical event content and business idempotency."""
import hashlib
import json

from .errors import DomainError


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def duplicate(previous, expected):
    if previous == expected:
        return "duplicate"
    raise DomainError("content_conflict", 409)
