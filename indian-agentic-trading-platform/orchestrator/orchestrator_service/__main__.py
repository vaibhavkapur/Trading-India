"""HTTP entry point for the orchestrator (loopback only, signed requests from the BFF only)."""
from __future__ import annotations

import json
import os
import pathlib
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import provider, svcauth, tools
from .agent import Agent

MAX_BODY = 64 << 10


def main() -> None:
    mode = os.environ.get("TRADING_MODE", "fixture") or "fixture"
    if mode not in ("fixture", "paper"):
        sys.exit("orchestrator: mode %r is not activated" % mode)
    try:
        llm = provider.from_env(os.environ, pathlib.Path(__file__).resolve().parents[2])
    except ValueError as e:
        sys.exit("orchestrator: %s; refusing to start rather than silently ignore the setting" % e)
    try:
        secret = bytes.fromhex(os.environ["IATP_SERVICE_SECRET"])
        assert len(secret) >= 32
    except (KeyError, ValueError, AssertionError):
        sys.exit("orchestrator: IATP_SERVICE_SECRET is missing (run `make up`)")
    agent = Agent(tools.LiveBackend(os.environ.get("IATP_COORDINATOR_URL", "http://127.0.0.1:8081"), secret), llm)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # no request bodies or principals in logs
            pass

        def _send(self, status: int, body: dict) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/healthz":
                return self._send(200, {"status": "ok", "mode": mode, "write_tools": list(tools.WRITE_TOOLS), "planner": "deterministic",
                                        "model_provider": llm.name if llm else None, "network_model_calls": False})
            self._send(404, {"error": {"code": "NOT_FOUND", "message": "no such endpoint"}})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                return self._send(413, {"error": {"code": "TOO_LARGE", "message": "request too large"}})
            body = self.rfile.read(length)
            try:
                service, principal = svcauth.verify(secret, "POST", self.path, self.headers, body)
                if service != "bff":
                    raise PermissionError("only the BFF may call the orchestrator")
            except PermissionError as e:
                return self._send(401, {"error": {"code": "UNAUTHENTICATED", "message": str(e)}})
            try:
                req = json.loads(body.decode("utf-8")) if body.strip() else {}
                if not isinstance(req, dict):
                    raise ValueError("body must be an object")
                parts = self.path.strip("/").split("/")
                if parts == ["internal", "v1", "agent", "sessions"]:
                    return self._send(201, agent.create_session(principal))
                if len(parts) == 6 and parts[:4] == ["internal", "v1", "agent", "sessions"] and parts[5] == "messages":
                    extra = set(req) - {"text", "selections"}
                    if extra:
                        raise tools.ToolError("INVALID_INPUT", "unknown field(s): %s" % ", ".join(sorted(extra)))
                    return self._send(200, agent.handle(principal, parts[4], req.get("text", ""), req.get("selections")))
                self._send(404, {"error": {"code": "NOT_FOUND", "message": "no such endpoint"}})
            except tools.ToolError as e:
                status = {"NOT_FOUND": 404, "INVALID_INPUT": 400, "INVALID_ARGUMENTS": 400, "BUDGET_EXHAUSTED": 429, "UNAVAILABLE": 503}.get(e.code, 422)
                self._send(status, {"error": {"code": e.code, "message": e.message}})
            except ValueError as e:
                self._send(400, {"error": {"code": "INVALID_INPUT", "message": str(e)}})
            except Exception as e:  # never leak a stack trace to the caller
                sys.stderr.write("orchestrator error: %r\n" % (e,))
                self._send(500, {"error": {"code": "INTERNAL", "message": "orchestrator error"}})

    addr = os.environ.get("IATP_ORCHESTRATOR_ADDR", "127.0.0.1:8000")
    host, port = addr.rsplit(":", 1)
    if host not in ("127.0.0.1", "::1"):
        sys.exit("orchestrator must bind a loopback address")
    ThreadingHTTPServer((host, int(port)), Handler).serve_forever()


if __name__ == "__main__":
    main()
