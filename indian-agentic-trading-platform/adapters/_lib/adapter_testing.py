"""Helpers for adapters/<component>/test_adapter.py."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "adapters" / "_lib"))
import iatp_adapter as lib  # noqa: E402,F401


def call(component: str, op: str, request: dict | None = None, timeout: float = 300, env: dict | None = None) -> dict:
    """Invoke an adapter op exactly as the coordinator does and return the parsed envelope."""
    import os
    e = dict(os.environ)
    e.update(env or {})
    cp = subprocess.run([sys.executable, str(ROOT / "adapters" / component / "adapter.py"), op],
                        input=json.dumps(request or {}).encode(), capture_output=True, timeout=timeout, env=e)
    try:
        out = json.loads(cp.stdout.decode("utf-8"))
    except ValueError:
        raise AssertionError("adapter printed no JSON envelope (rc=%d): %s" % (cp.returncode, cp.stderr.decode()[-1500:]))
    out["_rc"] = cp.returncode
    return out


def serve(component: str, requests: list, timeout: float = 300, env: dict | None = None) -> list:
    """Send (op, request) pairs to one long-lived `adapter.py worker` process, as the coordinator's worker pool does, and
    return the envelopes in order. The worker is closed (stdin EOF) at the end."""
    import os
    e = dict(os.environ)
    e.update(env or {})
    lines = "".join(json.dumps({"op": op, "request": req or {}}) + "\n" for op, req in requests)
    cp = subprocess.run([sys.executable, str(ROOT / "adapters" / component / "adapter.py"), "worker"], input=lines.encode(), capture_output=True,
                        timeout=timeout, env=e)
    out = [json.loads(ln) for ln in cp.stdout.decode("utf-8").splitlines() if ln.strip()]
    if len(out) != len(requests) or cp.returncode != 0:
        raise AssertionError("worker answered %d of %d requests (rc=%d): %s" % (len(out), len(requests), cp.returncode, cp.stderr.decode()[-1500:]))
    return out


def serve_worker_matches_one_shot(self) -> None:
    """Attached to every adapter's ContractTest by the integration runner: a worker gives the same envelopes as
    one process per call, keeps working after a domain error, and refuses ops that must run as their own process."""
    one = call(self.component, "contract_version")
    caps = call(self.component, "capabilities")
    got = serve(self.component, [("contract_version", {}), ("no_such_op", {}), ("capabilities", {}), ("build", {}), ("start", {}),
                                 ("contract_version", {"amount": 1.5}), ("contract_version", {})])
    self.assertEqual((got[0]["ok"], got[0]["result"], got[0]["evidence"]["output_hash"]), (True, one["result"], one["evidence"]["output_hash"]))
    self.assertEqual(got[1]["error"]["code"], "UNSUPPORTED")
    self.assertEqual(got[2]["ok"], caps["ok"])
    if caps["ok"]:
        self.assertEqual(sorted(got[2]["result"]), sorted(caps["result"]))
    self.assertEqual((got[3]["error"]["code"], got[4]["error"]["code"]), ("UNSUPPORTED", "UNSUPPORTED"))
    self.assertEqual(got[5]["error"]["code"], "INVALID_INPUT")           # a float never reaches an op
    self.assertEqual(got[6]["evidence"]["output_hash"], one["evidence"]["output_hash"])  # still alive and unchanged after the errors


class AdapterTestCase(unittest.TestCase):
    component = ""
    maxDiff = None

    def ok(self, op: str, request: dict | None = None, **kw) -> dict:
        res = call(self.component, op, request, **kw)
        self.assertTrue(res.get("ok"), "expected ok from %s: %s" % (op, json.dumps(res.get("error"))[:1200]))
        self.assertIn("output_hash", res["evidence"])
        return res["result"]

    def err(self, op: str, request: dict | None, code: str, **kw) -> dict:
        res = call(self.component, op, request, **kw)
        self.assertFalse(res.get("ok"), "expected error %s from %s, got ok: %s" % (code, op, json.dumps(res.get("result"))[:600]))
        self.assertEqual(res["error"]["code"], code, res["error"])
        return res["error"]

    def assertValid(self, schema_version: str, doc: dict) -> None:
        lib.validate(schema_version, doc)

    def scenario(self) -> "lib.Scenario":
        return lib.Scenario()
