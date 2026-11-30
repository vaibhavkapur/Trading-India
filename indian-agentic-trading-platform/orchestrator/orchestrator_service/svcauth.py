"""Service-to-service request signing (mirror of internal/svcauth)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

MAX_SKEW = 30


def _mac(secret: bytes, method: str, uri: str, ts: str, service: str, principal: str, body: bytes) -> str:
    m = hmac.new(secret, digestmod=hashlib.sha256)
    for part in (method, uri, ts, service, principal, hashlib.sha256(body).hexdigest()):
        m.update(part.encode("utf-8"))
        m.update(b"\n")
    return m.hexdigest()


def sign(secret: bytes, service: str, method: str, uri: str, principal: dict, body: bytes) -> dict:
    p = base64.urlsafe_b64encode(json.dumps(principal, separators=(",", ":")).encode()).rstrip(b"=").decode()
    ts = str(int(time.time()))
    return {"X-Iatp-Principal": p, "X-Iatp-Timestamp": ts, "X-Iatp-Service": service,
            "X-Iatp-Signature": _mac(secret, method, uri, ts, service, p, body)}


def verify(secret: bytes, method: str, uri: str, headers, body: bytes):
    """Returns (service, principal) or raises PermissionError."""
    ts, p, service = headers.get("X-Iatp-Timestamp", ""), headers.get("X-Iatp-Principal", ""), headers.get("X-Iatp-Service", "")
    try:
        if abs(time.time() - int(ts)) > MAX_SKEW or not p or not service:
            raise ValueError
        want = _mac(secret, method, uri, ts, service, p, body)
        if not hmac.compare_digest(want, headers.get("X-Iatp-Signature", "")):
            raise ValueError
        principal = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        if not principal.get("user_id") or not principal.get("workspace_id"):
            raise ValueError
    except (ValueError, TypeError):
        raise PermissionError("request is not signed by a trusted flagship service")
    return service, principal
