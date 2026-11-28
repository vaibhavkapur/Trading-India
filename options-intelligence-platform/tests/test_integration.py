import io
import json
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory

from options_intel.analytics import analyze
from options_intel.domain import load_bundle
from options_intel.reports import dashboard, report, write_atomic
from options_intel.server import Service, handler


class MemorySocket:
    """Drive the actual HTTP request parser without a listening TCP port."""

    def __init__(self, message):
        self.message = message
        self.output = bytearray()

    def makefile(self, *args):
        return io.BytesIO(self.message)

    def sendall(self, data):
        self.output.extend(data)

    def settimeout(self, timeout):
        pass


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.service = Service(analyze(load_bundle()))

    def request(self, target, method="GET"):
        request = MemorySocket(f"{method} {target} HTTP/1.0\r\nHost: localhost\r\n\r\n".encode())
        logs = io.StringIO()
        with redirect_stderr(logs):
            handler(self.service)(request, ("127.0.0.1", 12345), None)
        headers, body = bytes(request.output).split(b"\r\n\r\n", 1)
        return int(headers.split()[1]), body, json.loads(logs.getvalue())

    def test_http_entry_points_and_health(self):
        self.assertIn(b"NIFTY option chain", self.request("/")[1])
        c = json.loads(self.request("/api/v1/chain")[1])
        contract = "OPT:NIFTY:20261201:C:24500.0000"
        response = self.request(
            "/api/v1/payoff?contract_id=" + contract + "&settlement=24500&settlement=24600&lots=-1"
        )
        self.assertEqual(response[0], 200)
        self.assertEqual(len(json.loads(response[1])["points"]), 2)
        self.assertEqual(json.loads(response[1])["snapshot_id"], c["snapshot_id"])
        self.assertEqual(
            json.loads(self.request("/api/v1/capabilities")[1])["live_checks"], "unverified"
        )
        health = json.loads(self.request("/health")[1])
        self.assertEqual(health["completed_requests"]["ok"], 4)
        self.assertEqual(health["coverage"]["priced"], 16)

    def test_invalid_queries_errors_and_redacted_logs(self):
        cid = "contract_id=OPT:NIFTY:20261201:C:24500.0000"
        for path, method, status, code in [
            ("/api/v1/chain?token=PRIVATE_SENTINEL", "GET", 400, "invalid_input"),
            ("/unknown", "GET", 404, "not_found"),
            ("/api/v1/chain", "POST", 405, "method_not_allowed"),
            ("/api/v1/payoff?contract_id=unknown&settlement=100", "GET", 404, "not_found"),
            ("/api/v1/payoff?" + cid + "&settlement=-1", "GET", 400, "invalid_input"),
            ("/api/v1/payoff?" + cid + "&settlement=100&lots=0", "GET", 400, "invalid_input"),
            ("/api/v1/payoff?" + cid + "&lots=2", "GET", 400, "invalid_input"),
            (
                "/api/v1/payoff?contract_id=OPT:NIFTY:20261124:P:24500.0000&settlement=100",
                "GET",
                422,
                "unavailable_premium",
            ),
        ]:
            with self.subTest(path=path):
                actual, body, log = self.request(path, method)
                self.assertEqual(actual, status)
                result = json.loads(body)
                self.assertEqual(result["error"], code)
                self.assertEqual(result["correlation_id"], log["request_id"])
                self.assertNotIn("PRIVATE_SENTINEL", json.dumps(log) + body.decode())

    def test_repeatable_report_and_restarted_service(self):
        chain = self.service.chain
        fresh = Service(analyze(load_bundle()))
        self.assertEqual(report(chain), report(fresh.chain))
        self.assertEqual(self.service.html, fresh.html)
        html = dashboard(chain)
        self.assertNotIn("PAYLOAD_JSON", html)
        self.assertNotIn('src="http', html)
        self.assertEqual(fresh.counts, {})
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "reports" / "validation.json"
            for i in range(2):
                write_atomic(p, json.dumps(report(chain)))
            self.assertEqual(json.loads(p.read_text())["chain"], chain)
