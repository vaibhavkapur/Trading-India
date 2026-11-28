"""Local synchronous HTTP interface. Only immutable, preloaded fixture reads are routed."""

import json
import sys
from collections import Counter
from http.server import BaseHTTPRequestHandler, HTTPServer
from time import perf_counter
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from .analytics import payoff
from .domain import VERSION, Fault, decimal, require
from .reports import capabilities, dashboard

STATUS = {
    "permission_denied": 403,
    "unsupported_capability": 422,
    "not_found": 404,
    "source_unavailable": 503,
    "unavailable_premium": 422,
    "method_not_allowed": 405,
}


class Service:
    def __init__(self, chain):
        self.chain = chain
        self.html = dashboard(chain)
        self.providers = capabilities()
        self.counts = Counter()
        self.elapsed_ms = 0.0

    def get(self, path, params):
        if path == "/api/v1/payoff":
            require(
                set(params) <= {"contract_id", "lots", "settlement"}
                and len(params.get("contract_id", [])) == 1,
                "one contract_id required",
            )
            rows = self.chain["rows"]
            row = next((r for r in rows if r["contract_id"] == params["contract_id"][0]), None)
            if row is None:
                raise Fault("not_found", "unknown contract")
            values = params.get("settlement", [])
            require(1 <= len(values) <= 32, "supply 1 to 32 settlement values")
            lot_values = params.get("lots", ["1"])
            require(len(lot_values) == 1, "supply one signed lot count")
            try:
                lots = int(lot_values[0])
            except ValueError as exc:
                raise Fault("invalid_input", "invalid lot count") from exc
            return {
                "schema_version": VERSION,
                "snapshot_id": self.chain["snapshot_id"],
                **payoff(row, [decimal(s) for s in values], lots),
            }
        require(not params, "unexpected query parameter")
        if path == "/":
            return self.html
        if path == "/api/v1/chain":
            return self.chain
        if path == "/api/v1/capabilities":
            return self.providers
        if path == "/health":
            return {
                "schema_version": VERSION,
                "status": "ready",
                "mode": "fixture",
                "snapshot_id": self.chain["snapshot_id"],
                "completed_requests": dict(self.counts),
                "processing_ms_total": round(self.elapsed_ms, 3),
                "coverage": self.chain["summary"],
            }
        raise Fault("not_found", "unknown route")


def handler(service):
    class ReadHandler(BaseHTTPRequestHandler):
        timeout = 5
        server_version = "OptionsFixture"
        sys_version = ""

        def log_message(self, *_):
            pass

        def dispatch(self):
            start = perf_counter()
            correlation = uuid4().hex
            code, status = "ok", 200
            try:
                if self.command != "GET":
                    raise Fault("method_not_allowed", "only GET is supported")
                url = urlsplit(self.path)
                require(len(self.path) <= 4096, "request too long")
                try:
                    params = (
                        parse_qs(
                            url.query,
                            keep_blank_values=True,
                            strict_parsing=True,
                            max_num_fields=34,
                        )
                        if url.query
                        else {}
                    )
                except ValueError as exc:
                    raise Fault("invalid_input", "invalid query string") from exc
                body = service.get(url.path, params)
            except Fault as exc:
                code = exc.code
                status = STATUS.get(code, 400)
                body = {
                    "schema_version": VERSION,
                    "error": code,
                    "message": str(exc),
                    "correlation_id": correlation,
                }
            except ValueError:
                code, status = "invalid_input", 400
                body = {"schema_version": VERSION, "error": code, "correlation_id": correlation}
            is_html = isinstance(body, str)
            encoded = (body if is_html else json.dumps(body, allow_nan=False)).encode("utf-8")
            self.send_response(status)
            self.send_header(
                "Content-Type", ("text/html" if is_html else "application/json") + "; charset=utf-8"
            )
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("X-Correlation-Id", correlation)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(encoded)
            elapsed = (perf_counter() - start) * 1000
            service.counts[code] += 1
            service.elapsed_ms += elapsed
            print(
                json.dumps(
                    {
                        "request_id": correlation,
                        "status": status,
                        "outcome": code,
                        "duration_ms": round(elapsed, 3),
                    }
                ),
                file=sys.stderr,
            )

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = dispatch

    return ReadHandler


def serve(chain, port):
    with HTTPServer(("127.0.0.1", port), handler(Service(chain))) as server:
        print(f"Fixture dashboard at http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
