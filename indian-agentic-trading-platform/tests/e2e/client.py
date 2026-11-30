"""Minimal BFF client used by the end-to-end tests and demos (standard library only)."""
from __future__ import annotations

import http.cookiejar
import json
import os
import pathlib
import secrets
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]


def login_code() -> str:
    for line in (ROOT / ".run" / "secrets.env").read_text().splitlines():
        if line.startswith("IATP_DEV_LOGIN_CODE="):
            return line.split("=", 1)[1]
    raise SystemExit("no dev login code; run `make up`")


class Client:
    def __init__(self, base: str | None = None):
        self.base = (base or os.environ.get("IATP_BFF_URL") or "http://127.0.0.1:8080").rstrip("/")
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = ""

    def call(self, method: str, path: str, body=None, key: str | None = None, headers: dict | None = None, raw: bool = False):
        """Returns (status, parsed_json_or_text). Never raises on an HTTP error status."""
        h = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h.setdefault("Content-Type", "application/json")
        if method != "GET" and "X-CSRF-Token" not in h and self.csrf:
            h["X-CSRF-Token"] = self.csrf
        if key:
            h["Idempotency-Key"] = key
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=h)
        try:
            with self.opener.open(req, timeout=180) as resp:
                status, text = resp.status, resp.read().decode()
        except urllib.error.HTTPError as e:
            status, text = e.code, e.read().decode()
        if raw:
            return status, text
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, text

    def login(self, user: str = "usr_demo", code: str | None = None):
        status, body = self.call("POST", "/api/v1/session", {"user_id": user, "login_code": code or login_code()})
        if status == 200:
            self.csrf = body["csrf_token"]
        return status, body

    def get(self, path):
        return self.call("GET", "/api/v1" + path)

    def post(self, path, body=None, key=None):
        return self.call("POST", "/api/v1" + path, body if body is not None else {}, key)

    @staticmethod
    def key(prefix: str = "e2e") -> str:
        return "%s-%s" % (prefix, secrets.token_hex(8))
