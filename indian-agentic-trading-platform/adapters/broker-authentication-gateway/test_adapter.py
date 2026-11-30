import hashlib
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib  # noqa: E402

C = "broker-authentication-gateway"
CAPS = ["holdings.read", "positions.read", "funds.read", "quotes.read"]
SCOPE = {"holdings.read": "portfolio.read", "positions.read": "portfolio.read", "funds.read": "portfolio.read",
         "quotes.read": "marketdata.read"}
AUTHORISED = ["acct_zerodha_main", "acct_upstox_main", "acct_groww_main", "acct_dhan_main"]


def native_account_id(broker: str, label: str, mode: str = "fixture") -> str:
    """The component's documented id derivation, recomputed here independently of the adapter."""
    return "acct_" + hashlib.sha256(("bag.account/v1\x00%s\x00%s\x00%s" % (broker, mode, label)).encode()).hexdigest()[:20]


class Base(AdapterTestCase):
    component = C
    projected = None

    @classmethod
    def setUpClass(cls):
        # Each class starts from the scenario state: a previous run may have revoked an account at run time.
        res = call(C, "project", {"reset": True})
        assert res["ok"], res
        cls.projected = {a["account_ref"]: a for a in res["result"]["accounts"]}
        assert call(C, "start")["ok"]

    @classmethod
    def tearDownClass(cls):
        call(C, "stop")

    def check(self, ref, cap, ws="ws_demo", **extra):
        return self.ok("check_access", dict({"account_ref": ref, "capability": cap, "workspace_id": ws}, **extra))

    def grants(self):
        return {g["account_ref"]: g for g in self.scenario().json("accounts.json")["grants"]}


class ContractTest(Base):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.broker-authentication-gateway/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["schema_version"], h["native"]["mode"]), ("ok", "bag.health_report/v1", "fixture"))
        self.assertEqual(len(h["native"]["accounts"]), 6)
        caps = self.ok("capabilities")
        self.assertEqual(caps["writes"], ["revoke"])
        self.assertEqual(caps["access_capabilities"], sorted(CAPS))
        self.assertEqual(caps["handle_scopes"], ["marketdata.read", "portfolio.read"])
        self.assertEqual(sorted(b["broker"] for b in caps["native"]["brokers"]), ["dhan", "groww", "upstox", "zerodha"])

    def test_projection_maps_every_scenario_account_to_a_native_account_and_read_handle(self):
        accounts = self.scenario().json("accounts.json")["accounts"]
        self.assertEqual(sorted(self.projected), sorted(a["account_ref"] for a in accounts))
        for a in accounts:
            p = self.projected[a["account_ref"]]
            self.assertEqual(p["native_account_id"], native_account_id(a["broker"], a["account_ref"]), a["account_ref"])
            self.assertEqual(p["native_label"], a["account_ref"])
            self.assertRegex(p["handle_id"], r"^hnd_[0-9a-f]{24}$")
            self.assertEqual(p["scopes"], ["marketdata.read", "portfolio.read"])
            self.assertEqual(p["status"], "revoked" if a["account_ref"] == "acct_groww_closed" else "active")
            self.assertEqual(p["session"], "key_approval" if a["broker"] == "groww" else "redirect_callback")
        on_disk = json.loads((lib.run_dir(C) / "projection.json").read_text())
        self.assertEqual({a["account_ref"]: a["handle_id"] for a in on_disk["accounts"]},
                         {r: p["handle_id"] for r, p in self.projected.items()})
        self.assertEqual(on_disk["input_files"]["scenario:accounts.json"], lib.file_sha256(self.scenario().path("accounts.json")))

    def test_check_access_shape_comes_from_the_native_handle_check(self):
        r = self.check("acct_zerodha_main", "quotes.read")
        self.assertEqual(sorted(r), ["account_ref", "allowed", "capability", "code", "denied_by", "grant_id", "handle_id",
                                     "message", "native", "scope"])
        self.assertIs(r["allowed"], True)
        self.assertIsNone(r["code"])
        self.assertEqual(r["scope"], "marketdata.read")
        self.assertEqual(r["native"]["handle_id"], self.projected["acct_zerodha_main"]["handle_id"])
        self.assertEqual(r["native"]["checked"], {"method": "GET", "path": "/quote"})
        self.assertRegex(r["native"]["token_id"], r"^tok_[0-9a-f]{24}$")
        # the native audit trail logged the decision request for exactly this handle
        log = (lib.run_dir(C) / "daemon.log").read_text()
        self.assertIn("/v1/handles/%s/check" % r["handle_id"], log)

    def test_inventory_shape(self):
        inv = self.ok("inventory", {"account_ref": "acct_dhan_main"})
        self.assertEqual(inv["native"]["schema_version"], "bag.capability_snapshot/v1")
        by_name = {c["name"]: c for c in inv["capabilities"]}
        for c in inv["capabilities"]:
            self.assertEqual(sorted(c), ["detail", "evidence", "name", "status"])
            self.assertIn(c["status"], ("supported", "unsupported", "not_entitled", "unknown"))
        self.assertEqual(by_name["api.portfolio.read"]["status"], "supported")
        self.assertEqual(by_name["account.active"]["evidence"], "broker_api:GET /v2/profile")
        self.assertIsInstance(inv["warnings"], list)

    def test_admin_token_stays_private(self):
        started = self.ok("start")
        self.assertEqual(started["admin_token_file_mode"], "0600")
        rd = lib.run_dir(C)
        token_file = rd / "admin.token"
        self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)
        token = token_file.read_text()
        self.assertGreaterEqual(len(token), 32)
        for f in (rd / "daemon.log", rd / "daemon.json", rd / "projection.json"):
            self.assertNotIn(token, f.read_text(), f.name)
        for op, req in (("start", {}), ("health", {}), ("capabilities", {}), ("project", {}), ("selftest", {}),
                        ("check_access", {"account_ref": "acct_upstox_main", "capability": "funds.read", "workspace_id": "ws_demo"}),
                        ("inventory", {"account_ref": "acct_upstox_main"})):
            res = call(C, op, req)
            self.assertTrue(res["ok"], res)
            self.assertNotIn(token, json.dumps(res), op)
        # without the token the native admin API refuses, so the handle check cannot be reached around the adapter
        status, body = lib.http_json("POST", "http://127.0.0.1:%d/v1/handles/%s/check" % (lib.port(C), self.projected["acct_upstox_main"]["handle_id"]),
                                     {"mode": "fixture", "consumer": "flagship.read", "method": "GET", "url": "http://127.0.0.1/x"})
        self.assertEqual(status, 403)


class ScenarioTest(Base):
    def test_four_authorised_accounts_are_allowed_exactly_their_granted_capabilities(self):
        grants = self.grants()
        allowed = 0
        for ref in AUTHORISED:
            for cap in CAPS:
                r = self.check(ref, cap)
                granted = cap in grants[ref]["capabilities"]
                self.assertIs(r["allowed"], granted, (ref, cap, r))
                self.assertEqual(r["scope"], SCOPE[cap], (ref, cap))
                self.assertIs(r["native"]["allowed"], True, (ref, cap))
                self.assertEqual(r["native"]["handle_id"], self.projected[ref]["handle_id"])
                allowed += granted
        self.assertEqual(allowed, 15)  # 4 accounts x 4 capabilities, minus dhan positions.read

    def test_capability_missing_from_the_grant_is_denied_by_the_adapter_layer(self):
        self.assertNotIn("positions.read", self.grants()["acct_dhan_main"]["capabilities"])
        r = self.check("acct_dhan_main", "positions.read")
        self.assertEqual((r["allowed"], r["code"], r["denied_by"]), (False, "CAPABILITY_NOT_GRANTED", "adapter.scenario_grant"))
        # the native scope is coarser (portfolio.read covers positions), so the native check alone would allow it
        self.assertEqual((r["native"]["allowed"], r["native"]["scope"], r["native"]["checked"]["path"]), (True, "portfolio.read", "/v2/positions"))
        self.assertEqual(self.check("acct_dhan_main", "holdings.read")["denied_by"], None)

    def test_revoked_scenario_grant_is_denied_with_the_native_code(self):
        self.assertIsNotNone(self.grants()["acct_groww_closed"]["revoked_at"])
        for cap in CAPS:
            r = self.check("acct_groww_closed", cap)
            self.assertEqual((r["allowed"], r["code"], r["denied_by"]), (False, "AUTH_REVOKED", "native.handle_check"), cap)
            self.assertEqual(r["native"]["code"], "AUTH_REVOKED")
        health = {a["account_ref_id"]: a for a in self.ok("health")["native"]["accounts"]}
        closed = health[self.projected["acct_groww_closed"]["native_account_id"]]
        self.assertEqual((closed["auth_state"], closed["active_handles"]), ("revoked", 0))

    def test_run_time_revoke_denies_immediately_and_survives_restart(self):
        def restore():
            res = call(C, "project", {"reset": True})
            assert res["ok"], res
            type(self).projected = {a["account_ref"]: a for a in res["result"]["accounts"]}
            assert call(C, "start")["ok"]
        self.addCleanup(restore)
        ref, before = "acct_dhan_main", self.projected["acct_dhan_main"]
        self.assertIs(self.check(ref, "holdings.read")["allowed"], True)
        res = self.ok("revoke", {"account_ref": ref, "reason": "operator revoked dhan at run time"})
        self.assertEqual((res["revoked"], res["handles_revoked"]), (True, 1))
        self.assertEqual(res["native"]["account_ref_id"], before["native_account_id"])
        self.assertEqual((res["native"]["handle"]["id"], res["native"]["handle"]["status"], res["native"]["handle"]["revoked_reason"]),
                         (before["handle_id"], "revoked", "operator revoked dhan at run time"))
        self.assertIs(res["native"]["secret_purged"], True)
        for cap in ("holdings.read", "funds.read", "quotes.read"):
            r = self.check(ref, cap)
            self.assertEqual((r["allowed"], r["code"], r["denied_by"]), (False, "AUTH_REVOKED", "native.handle_check"), cap)
        self.assertIs(self.check("acct_zerodha_main", "holdings.read")["allowed"], True)  # other accounts untouched
        self.assertEqual(self.ok("revoke", {"account_ref": ref, "reason": "again"})["handles_revoked"], 0)
        # restart: the revocation is native persisted state, not adapter memory
        self.assertIs(self.ok("stop")["stopped"], True)
        self.err("check_access", {"account_ref": ref, "capability": "holdings.read", "workspace_id": "ws_demo"}, "UNAVAILABLE")
        self.ok("start")
        self.assertEqual(self.check(ref, "holdings.read")["code"], "AUTH_REVOKED")
        # a plain re-projection must not quietly undo it either
        again = {a["account_ref"]: a for a in self.ok("project")["accounts"]}
        self.assertEqual((again[ref]["status"], again[ref]["handle_id"]), ("revoked", before["handle_id"]))
        self.assertEqual(self.check(ref, "holdings.read")["code"], "AUTH_REVOKED")
        # only an explicit reset rebuilds the scenario state: same native account, a new handle
        restore()
        after = self.projected[ref]
        self.assertEqual(after["native_account_id"], before["native_account_id"])
        self.assertNotEqual(after["handle_id"], before["handle_id"])
        self.assertIs(self.check(ref, "holdings.read")["allowed"], True)

    def test_other_workspace_account_is_addressable_only_from_its_workspace(self):
        r = self.check("acct_other_zerodha", "holdings.read", ws="ws_demo")
        self.assertEqual((r["allowed"], r["code"], r["denied_by"]), (False, "WORKSPACE_MISMATCH", "adapter.scenario_grant"))
        self.assertEqual((r["native"], r["handle_id"], r["grant_id"]), (None, None, None))  # nothing about the account leaks
        own = self.check("acct_other_zerodha", "holdings.read", ws="ws_other")
        self.assertEqual((own["allowed"], own["scope"], own["native"]["handle_id"]),
                         (True, "portfolio.read", self.projected["acct_other_zerodha"]["handle_id"]))
        self.assertEqual(self.check("acct_zerodha_main", "holdings.read", ws="ws_other")["code"], "WORKSPACE_MISMATCH")

    def test_projection_is_idempotent(self):
        first = {a["account_ref"]: (a["native_account_id"], a["handle_id"], a["status"]) for a in self.ok("project")["accounts"]}
        again = self.ok("project")
        self.assertEqual({a["account_ref"]: (a["native_account_id"], a["handle_id"], a["status"]) for a in again["accounts"]}, first)
        self.assertEqual(first, {r: (p["native_account_id"], p["handle_id"], p["status"]) for r, p in self.projected.items()})
        self.assertEqual({a["session"] for a in again["accounts"]}, {"kept"})
        self.assertEqual(again["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(len(self.ok("health")["native"]["accounts"]), 6)  # no duplicate native accounts

    def test_scenario_grant_window_applies_when_as_of_is_given(self):
        g = self.grants()["acct_upstox_main"]
        self.assertIs(self.check("acct_upstox_main", "funds.read", as_of=self.scenario().clock_start)["allowed"], True)
        late = self.check("acct_upstox_main", "funds.read", as_of=g["expires_at"])
        self.assertEqual((late["allowed"], late["code"], late["denied_by"]), (False, "GRANT_EXPIRED", "adapter.scenario_grant"))
        early = self.check("acct_upstox_main", "funds.read", as_of="2026-11-27T02:59:59Z")
        self.assertEqual((early["allowed"], early["code"]), (False, "GRANT_NOT_YET_VALID"))


class ErrorPathTest(Base):
    def test_write_scope_can_never_be_requested(self):
        for cap in ("orders.write", "orders.paper", "orders.read", "profile.read", ""):
            e = self.err("check_access", {"account_ref": "acct_zerodha_main", "capability": cap, "workspace_id": "ws_demo"}, "INVALID_INPUT")
            self.assertIn("orders.write", e["message"])
        for p in self.projected.values():
            self.assertNotIn("orders.write", p["scopes"])
        # the native handles themselves hold no write scope: the component refuses an order endpoint for them
        st = self.ok("selftest")
        self.assertEqual(st["read"], {"allowed": True, "code": None, "scope": "portfolio.read"})
        self.assertEqual((st["write_probe"]["allowed"], st["write_probe"]["code"], st["write_probe"]["message"]),
                         (False, "SCOPE_DENIED", "handle does not hold scope orders.write"))
        # no op accepts a scope list or grants a handle
        self.err("grant_handle", {"account_ref": "acct_zerodha_main", "scopes": ["orders.write"]}, "UNSUPPORTED")
        self.err("project", {"reset": "yes"}, "INVALID_INPUT")

    def test_invalid_requests(self):
        self.err("check_access", {"account_ref": "acct_nope", "capability": "funds.read", "workspace_id": "ws_demo"}, "NOT_FOUND")
        self.err("check_access", {"account_ref": "acct_zerodha_main", "capability": "funds.read"}, "INVALID_INPUT")  # workspace required
        self.err("check_access", {"capability": "funds.read", "workspace_id": "ws_demo"}, "INVALID_INPUT")
        self.err("check_access", {"account_ref": "acct_zerodha_main", "capability": "funds.read", "workspace_id": "ws_demo",
                                  "as_of": "2026-11-27 09:15"}, "INVALID_INPUT")
        self.err("revoke", {"account_ref": "acct_zerodha_main"}, "INVALID_INPUT")
        self.err("revoke", {"account_ref": "acct_nope", "reason": "x"}, "NOT_FOUND")
        e = self.err("revoke", {"account_ref": "acct_other_zerodha", "reason": "x", "workspace_id": "ws_demo"}, "DENIED")
        self.assertEqual(e["native"]["denied_by"], "adapter.scenario_grant")
        self.assertIs(self.check("acct_other_zerodha", "funds.read", ws="ws_other")["allowed"], True)  # the refused revoke did nothing
        self.err("inventory", {"account_ref": "acct_other_zerodha", "workspace_id": "ws_demo"}, "DENIED")
        self.err("inventory", {}, "INVALID_INPUT")

    def test_native_error_is_surfaced_with_its_code(self):
        # a revoked account has no capability snapshot: the component answers 409 STALE_INPUT
        e = self.err("inventory", {"account_ref": "acct_groww_closed"}, "STALE")
        self.assertEqual((e["native"]["native_code"], e["native"]["native_status"]), ("STALE_INPUT", 409))

    def test_daemon_down_is_unavailable_and_is_not_started_implicitly(self):
        self.addCleanup(lambda: call(C, "start"))
        self.ok("stop")
        for op, req in (("check_access", {"account_ref": "acct_zerodha_main", "capability": "funds.read", "workspace_id": "ws_demo"}),
                        ("health", {}), ("capabilities", {}), ("selftest", {}), ("inventory", {"account_ref": "acct_zerodha_main"}),
                        ("revoke", {"account_ref": "acct_zerodha_main", "reason": "x"})):
            self.err(op, req, "UNAVAILABLE")
        self.assertIsNone(lib.daemon_info(C))
        self.assertFalse((lib.run_dir(C) / "admin.token").exists())  # the token does not outlive the daemon
        self.ok("start")
        self.assertIs(self.check("acct_zerodha_main", "funds.read")["allowed"], True)  # the refused revoke did not happen

    def test_non_fixture_mode_is_refused(self):
        for m in ("live_read_only", "sandbox"):
            for op, req in (("check_access", {"account_ref": "acct_zerodha_main", "capability": "funds.read", "workspace_id": "ws_demo"}),
                            ("start", {}), ("project", {})):
                self.err(op, req, "DENIED", env={"TRADING_MODE": m})
        self.assertEqual(self.ok("health")["native"]["mode"], "fixture")
