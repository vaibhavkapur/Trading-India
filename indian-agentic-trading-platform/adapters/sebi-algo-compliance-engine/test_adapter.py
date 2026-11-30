import copy
import datetime
import json
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib  # noqa: E402

C = "sebi-algo-compliance-engine"
NSE, BSE = "fixture:NSE:CASH:EQ:FIXCO", "fixture:BSE:CASH:A:FIXCO"
AS_OF = "2026-11-27T03:45:12Z"
QUOTE_AT = "2026-11-27T03:45:10Z"
POLICY_ID = "pol-sebi-retail-algo-2025-v1"
POLICY_DIGEST = "sha256:3fed40ea18db4c3ba579b48f7c58c2ac3d2cdd5ebd23e08ac527c71baa44622c"
_seq = [0]


def grant(sc, grant_id: str) -> dict:
    return copy.deepcopy(next(g for g in sc.json("accounts.json")["grants"] if g["grant_id"] == grant_id))


def order_req(sc, grant_id="grant_zerodha_main", listing=NSE, qty=10, limit=12350, order_type="LIMIT", as_of=AS_OF, quote_at=QUOTE_AT, g=None, **over):
    g = g or grant(sc, grant_id)
    _seq[0] += 1
    o = {"order_ref": "ord_t%d_%d" % (int(time.time() * 1000) % 10 ** 9, _seq[0]), "account_ref": g["account_ref"], "broker": g["broker"],
         "listing_id": listing, "exchange": listing.split(":")[1], "side": "BUY", "quantity": qty, "limit_paise": limit,
         "order_type": order_type, "product": "DELIVERY"}
    o.update(over)
    return {"as_of": as_of, "order": o, "quote_observed_at": quote_at, "grant": g}


def codes(result: dict) -> list:
    return [r["code"] for r in result["reasons"]]


class Daemon(AdapterTestCase):
    component = C

    @classmethod
    def setUpClass(cls):
        res = call(C, "start")
        assert res["ok"], res.get("error")
        res = call(C, "kill_switch", {"active": False, "reason": "test reset", "actor": "test"})
        assert res["ok"], res.get("error")

    @classmethod
    def tearDownClass(cls):
        call(C, "kill_switch", {"active": False, "reason": "test reset", "actor": "test"})
        call(C, "stop")


class ContractTest(Daemon):
    def test_contract_version_health_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.sebi-algo-compliance-engine/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["policies_loaded"], h["native"]["audit_integrity"]["valid"]), ("ok", 1, True))
        self.assertEqual((h["pinned_policy"]["id"], h["pinned_policy"]["digest"]), (POLICY_ID, POLICY_DIGEST))
        caps = self.ok("capabilities")
        self.assertIs(caps["dispatch"], False)
        self.assertEqual(caps["native"]["policies"], [{"id": POLICY_ID, "version": "1.0.0"}])     # the later candidate policy is not loaded
        limits = {w["window_name"]: w for w in caps["native_limits"]["rate_windows"]}
        self.assertEqual((limits["retail_ops_1s"]["per_account_limit_ops"], limits["retail_ops_1s"]["cross_broker_entity_limit_ops"],
                          limits["retail_ops_1s"]["require_algo_reg_above_ops"]), (10, 10, 8))
        self.assertEqual((limits["retail_ops_60s"]["per_account_limit_ops"], limits["retail_ops_60s"]["cross_broker_entity_limit_ops"]), (120, 150))
        self.assertEqual(caps["native_limits"]["max_input_staleness_seconds"], 300)

    def test_evaluate_and_kill_switch_shapes(self):
        from adapter_testing import call as raw
        res = raw(C, "evaluate", order_req(self.scenario()))
        self.assertTrue(res["ok"], res.get("error"))
        r = res["result"]
        self.assertEqual(sorted(r), ["audit", "decision", "dispatch", "evaluated_at_wall_utc", "native", "policy_digest", "policy_version_id", "rate", "reasons"])
        self.assertIn(r["decision"], ("ALLOW", "DENY"))
        self.assertIs(r["dispatch"], False)
        self.assertEqual(sorted(r["rate"]), ["evaluated", "note", "reserved", "windows"])
        self.assertEqual(sorted((w["window_name"], w["scope_type"]) for w in r["rate"]["windows"]),
                         [("retail_ops_1s", "cross_broker_entity"), ("retail_ops_1s", "per_account"),
                          ("retail_ops_60s", "cross_broker_entity"), ("retail_ops_60s", "per_account")])
        self.assertEqual(res["evidence"]["clock_translation"]["scenario_anchor"], AS_OF)
        self.assertRegex(r["policy_digest"], r"^sha256:[0-9a-f]{64}$")
        st = self.ok("kill_switch_status")
        self.assertEqual((st["active"], st["scope"], st["native"]["schema_version"]), (False, "global", "sace.kill_switch_state/v1"))

    def test_projection_pins_one_policy(self):
        p = self.ok("project")
        self.assertEqual(p["pinned_policy"]["id"], self.scenario().json("policy.json")["compliance"]["policy_id"])
        self.assertEqual([x["id"] for x in p["policies_not_copied"]], ["pol-sebi-retail-algo-2025-expired", "pol-sebi-retail-algo-2026-v2"])
        files = sorted(f.name for f in (lib.run_dir(C) / "fixtures" / "policies").iterdir())
        self.assertEqual(files, ["sebi-retail-algo-v1.json"])
        self.assertEqual(p["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(self.ok("project")["input_files"], p["input_files"])


class ScenarioTest(Daemon):
    def test_valid_limit_delivery_order_is_allowed_under_the_pinned_policy(self):
        r = self.ok("evaluate", order_req(self.scenario()))
        self.assertEqual((r["decision"], r["reasons"]), ("ALLOW", []))
        self.assertEqual((r["policy_version_id"], r["policy_digest"]), (POLICY_ID, POLICY_DIGEST))
        self.assertIs(r["rate"]["reserved"], True)                       # the preview consumed quota
        self.assertTrue(all(w["used_ops"] >= 1 and not w["exceeded"] for w in r["rate"]["windows"]))
        self.assertEqual(r["native"]["order_context"]["policy_id_override"], POLICY_ID)
        self.assertEqual(r["native"]["instrument_evidence"]["tick_size_paise"], 5)
        self.assertEqual([c["rule_id"] for c in r["native"]["checks"] if not c["passed"]], [])
        self.assertEqual(len(r["native"]["checks"]), 18)
        self.assertIn("order notional 1235.00 INR within ceiling 250000.00 INR", [c["message"] for c in r["native"]["checks"]])
        # upstox account, BSE listing in its own lot (5) and tick (10)
        r2 = self.ok("evaluate", order_req(self.scenario(), "grant_upstox_main", listing=BSE, qty=10, limit=12350))
        self.assertEqual((r2["decision"], r2["policy_digest"]), ("ALLOW", POLICY_DIGEST))

    def test_market_order_is_denied(self):
        r = self.ok("evaluate", order_req(self.scenario(), order_type="MARKET", limit=None))
        self.assertEqual((r["decision"], codes(r)), ("DENY", ["ERR_INVALID_INPUT"]))
        self.assertEqual(r["reasons"][0]["rule_id"], "risk.max_notional")
        self.assertIn("unable to compute exact order notional", r["reasons"][0]["message"])
        self.assertIs(r["rate"]["reserved"], False)
        self.assertNotIn("price_paise", r["native"]["order_context"])

    def test_stale_quote_is_denied_with_native_bound(self):
        sc = self.scenario()
        r = self.ok("evaluate", order_req(sc, quote_at="2026-11-27T03:35:10Z"))             # 10 min 2 s old
        self.assertEqual((r["decision"], codes(r)), ("DENY", ["ERR_STALE_INPUT"]))
        self.assertEqual(r["reasons"][0]["rule_id"], "input.freshness")
        self.assertIn("outside freshness bound (5m0s)", r["reasons"][0]["message"])
        self.assertIs(r["rate"]["reserved"], False)
        future = self.ok("evaluate", order_req(sc, quote_at="2026-11-27T03:46:12Z"))        # 60 s ahead of as_of
        self.assertEqual(codes(future), ["ERR_STALE_INPUT"])
        # documented gap: the native bound is 300 s, so a 6 s old quote passes here (the coordinator enforces 5 s)
        self.assertEqual(self.ok("evaluate", order_req(sc, quote_at="2026-11-27T03:45:06Z"))["decision"], "ALLOW")

    def test_expired_and_revoked_grants_are_denied(self):
        sc = self.scenario()
        expired = grant(sc, "grant_zerodha_main")
        expired["expires_at"] = "2026-11-27T03:45:00Z"                                      # 12 s before as_of
        r = self.ok("evaluate", order_req(sc, g=expired))
        self.assertEqual((r["decision"], codes(r), r["reasons"][0]["rule_id"]), ("DENY", ["ERR_AUTH_INVALID"], "auth.session"))
        self.assertTrue(r["reasons"][0]["message"].startswith("auth token expired at "))
        after_close = self.ok("evaluate", order_req(sc, as_of="2026-11-27T18:30:00Z", quote_at="2026-11-27T18:29:59Z"))   # scenario grant expiry instant
        self.assertEqual(codes(after_close), ["ERR_AUTH_INVALID"])
        revoked = self.ok("evaluate", order_req(sc, "grant_groww_closed"))                   # revoked_at 03:30 < as_of
        self.assertEqual((revoked["decision"], codes(revoked)), ("DENY", ["ERR_AUTH_INVALID"]))
        self.assertEqual(revoked["reasons"][0]["message"], 'auth session status is "revoked" (require active)')
        self.assertEqual(revoked["native"]["auth_evidence"]["status"], "revoked")
        later = grant(sc, "grant_dhan_main")
        later["revoked_at"] = "2026-11-27T04:00:00Z"                                        # revoked after as_of: still active at as_of
        self.assertEqual(self.ok("evaluate", order_req(sc, g=later))["native"]["auth_evidence"]["status"], "active")
        # a read-only grant (no orders.paper) has no write scope
        ro = self.ok("evaluate", order_req(sc, "grant_groww_main"))
        self.assertEqual((ro["decision"], codes(ro), ro["reasons"][0]["rule_id"]), ("DENY", ["ERR_PERMISSION_DENIED"], "auth.write_scope"))
        self.assertNotIn("orders.write", ro["native"]["auth_evidence"]["scopes"])

    def test_lot_and_tick_come_from_the_listing(self):
        sc = self.scenario()
        r = self.ok("evaluate", order_req(sc, listing=BSE, qty=7, limit=12345))
        self.assertEqual((r["decision"], sorted(codes(r))), ("DENY", ["ERR_LOT_SIZE_INVALID", "ERR_PRICE_TICK_INVALID"]))
        self.assertIn("quantity 7 is not a multiple of lot_units 5", [x["message"] for x in r["reasons"]])
        self.assertEqual(self.ok("evaluate", order_req(sc, listing=NSE, qty=7, limit=12345))["decision"], "ALLOW")

    def test_kill_switch_denies_persists_across_restart_and_clears(self):
        sc = self.scenario()
        self.assertEqual(self.ok("evaluate", order_req(sc))["decision"], "ALLOW")
        on = self.ok("kill_switch", {"active": True, "reason": "integration test halt", "actor": "usr_demo"})
        self.assertEqual((on["active"], on["native"]["reason"], on["native"]["activated_by"]), (True, "integration test halt", "usr_demo"))
        try:
            r = self.ok("evaluate", order_req(sc))
            self.assertEqual((r["decision"], codes(r), r["reasons"][0]["rule_id"]), ("DENY", ["ERR_KILL_SWITCH_ACTIVE"], "control.kill_switch"))
            self.assertIn("integration test halt", r["reasons"][0]["message"])
            self.assertIs(r["rate"]["reserved"], False)
            self.assertIsNone(r["policy_version_id"])                                       # halted before policy resolution
            self.assertEqual(self.ok("stop"), {"stopped": True})
            self.err("kill_switch_status", {}, "UNAVAILABLE")
            state = json.loads((lib.run_dir(C) / "state" / "kill_switch.json").read_text())
            self.assertIs(state["global_active"], True)
            self.ok("start")
            st = self.ok("kill_switch_status")
            self.assertEqual((st["active"], st["native"]["reason"]), (True, "integration test halt"))
            self.assertEqual(st["changed_at"], on["changed_at"])
            self.assertEqual(codes(self.ok("evaluate", order_req(sc))), ["ERR_KILL_SWITCH_ACTIVE"])
        finally:
            off = self.ok("kill_switch", {"active": False, "reason": "integration test resume", "actor": "usr_demo"})
        self.assertIs(off["active"], False)
        self.assertIs(self.ok("kill_switch_status")["active"], False)
        self.assertEqual(self.ok("evaluate", order_req(sc))["decision"], "ALLOW")

    # -- rate windows -----------------------------------------------------------------------------------------

    def _rate_grant(self, sc, base: str, nonce: str, account: str) -> dict:
        g = grant(sc, base)
        g.update({"workspace_id": "ws_rate" + nonce, "owner_id": "usr_rate" + nonce, "account_ref": account + nonce,
                  "grant_id": "grant_rate_%s%s" % (g["broker"], nonce)})
        return g

    def _pump(self, sc, g, want_allow: int):
        """Issue paced evaluates (<= 8 per second, the native algo-registration threshold) until `want_allow` ALLOWs,
        then one more. Returns (first ALLOW, the next result, number of 1 s threshold denials seen on the way)."""
        allowed, first, threshold_denials = 0, None, 0
        while True:
            t0 = time.time()
            r = self.ok("evaluate", order_req(sc, g=g, qty=1))
            if allowed == want_allow:
                if codes(r) == ["ERR_ALGO_REGISTRATION_REQUIRED"]:
                    threshold_denials += 1
                    time.sleep(1.0)
                    continue
                return first, r, threshold_denials
            if r["decision"] == "ALLOW":
                allowed += 1
                first = first or r
            elif codes(r) == ["ERR_ALGO_REGISTRATION_REQUIRED"]:
                threshold_denials += 1
                time.sleep(1.0)
            else:
                return first, r, threshold_denials
            time.sleep(max(0.0, 0.135 - (time.time() - t0)))

    def test_rate_windows_per_account_and_cross_broker_entity(self):
        sc = self.scenario()

        def win(r, scope):
            return next(w for w in r["rate"]["windows"] if (w["window_name"], w["scope_type"]) == ("retail_ops_60s", scope))

        for attempt in range(3):
            sec = datetime.datetime.now(datetime.timezone.utc).second
            if sec > 20:                         # the native windows are tumbling wall-clock minutes; start early in one
                time.sleep(61 - sec)
            nonce = str(int(time.time()))
            a = self._rate_grant(sc, "grant_zerodha_main", nonce, "acct_ratea")
            b = self._rate_grant(sc, "grant_upstox_main", nonce, "acct_rateb")
            first, over, _n = self._pump(sc, a, 120)                                        # native per-account limit: 120 / 60 s
            if win(first, "per_account")["window_start_wall_utc"] != win(over, "per_account")["window_start_wall_utc"]:
                continue                                                                    # crossed a minute boundary; retry
            self.assertEqual((over["decision"], codes(over)), ("DENY", ["ERR_RATE_LIMIT_EXCEEDED"]))
            self.assertEqual(over["reasons"][0]["rule_id"], "rate.shared_gate")
            self.assertIn('per-account rate limit exceeded on window "retail_ops_60s" (120/120 ops used', over["reasons"][0]["message"])
            self.assertEqual(over["native"]["http_status"], 429)
            self.assertEqual((win(over, "per_account")["used_ops"], win(over, "per_account")["limit_ops"], win(over, "per_account")["exceeded"]), (120, 120, True))
            self.assertIs(over["rate"]["reserved"], False)
            # Same owner, different broker and account: the account window is fresh, but the entity window already
            # holds the 120 operations from the first broker. 30 more are allowed (entity limit 150), the next is denied.
            first_b, over_b, _n = self._pump(sc, b, 30)
            if win(first, "per_account")["window_start_wall_utc"] != win(over_b, "per_account")["window_start_wall_utc"]:
                continue
            self.assertEqual((win(first_b, "per_account")["used_ops"], win(first_b, "cross_broker_entity")["used_ops"]), (1, 121))
            self.assertNotEqual(win(first_b, "per_account")["scope_key_hash"], win(first, "per_account")["scope_key_hash"])
            self.assertEqual(win(first_b, "cross_broker_entity")["scope_key_hash"], win(first, "cross_broker_entity")["scope_key_hash"])
            self.assertEqual((over_b["decision"], codes(over_b)), ("DENY", ["ERR_CROSS_BROKER_LIMIT_EXCEEDED"]))
            self.assertIn('cross-broker entity rate limit exceeded on window "retail_ops_60s" (150/150 ops used', over_b["reasons"][0]["message"])
            self.assertEqual((win(over_b, "per_account")["used_ops"], win(over_b, "per_account")["exceeded"]), (30, False))
            self.assertEqual((win(over_b, "cross_broker_entity")["used_ops"], win(over_b, "cross_broker_entity")["exceeded"]), (150, True))
            # a different owner is a different entity and is not affected in the same minute
            other = self.ok("evaluate", order_req(sc, "grant_other_zerodha", qty=1))
            self.assertEqual(other["decision"], "ALLOW")
            self.assertNotEqual(win(other, "cross_broker_entity")["scope_key_hash"], win(first, "cross_broker_entity")["scope_key_hash"])
            return
        self.fail("could not fit the rate sequence inside one wall-clock minute in 3 attempts")

    def test_audit_chain_verifies_and_counts_every_evaluation(self):
        sc = self.scenario()
        before = self.ok("audit_verify")
        self.assertIs(before["valid"], True)
        allow = self.ok("evaluate", order_req(sc))
        deny = self.ok("evaluate", order_req(sc, order_type="MARKET", limit=None))
        after = self.ok("audit_verify")
        self.assertIs(after["valid"], True)
        self.assertEqual(after["records_checked"], before["records_checked"] + 2)            # ALLOW and DENY are both recorded
        self.assertEqual(after["last_hash"], deny["audit"]["hash"])
        self.assertNotEqual(allow["audit"]["hash"], deny["audit"]["hash"])
        log = (lib.run_dir(C) / "state" / "audit_log.jsonl").read_text().splitlines()
        self.assertEqual(len(log), after["records_checked"])
        last = json.loads(log[-1])
        self.assertEqual((last["record_hash"], last["verdict"], last["error_codes"]), (deny["audit"]["hash"], "DENY", ["ERR_INVALID_INPUT"]))


class ErrorPathTest(Daemon):
    def test_dispatch_is_never_requested_and_network_sandbox_is_off(self):
        sc = self.scenario()
        req = order_req(sc)
        req["dispatch"] = True                                                              # not part of the contract: ignored
        r = self.ok("evaluate", req)
        self.assertEqual((r["decision"], r["dispatch"]), ("ALLOW", False))
        self.assertNotIn("execution.sandbox_dispatch", [c["rule_id"] for c in r["native"]["checks"]])
        self.err("dispatch", req, "UNSUPPORTED")
        self.err("policy_review", {}, "UNSUPPORTED")
        source = (pathlib.Path(__file__).parent / "adapter.py").read_text()
        self.assertIn('"dispatch": False}', source)
        self.assertNotIn('"dispatch": True', source)
        info = json.loads((lib.run_dir(C) / "daemon.json").read_text())
        proc = pathlib.Path("/proc/%d" % info["pid"])
        if (proc / "environ").exists():     # Linux: the command line and environment are separate files
            env = " ".join((proc / f).read_bytes().replace(b"\0", b" ").decode("utf-8", "replace") for f in ("cmdline", "environ"))
        else:                               # macOS: `ps -E` appends the environment to the command
            env = subprocess.run(["ps", "-wwE", "-p", str(info["pid"]), "-o", "command="], capture_output=True, text=True).stdout
        self.assertIn("compliance-engine serve", env)
        self.assertIn("TRADING_MODE=fixture", env)                                          # the environment is visible in this listing
        self.assertNotIn("COMPLIANCE_SANDBOX_NETWORK_ENABLED", env)
        self.assertNotIn("SANDBOX_TOKEN", env)
        self.assertIn("-addr 127.0.0.1:%d" % lib.port(C), env)
        for line in (lib.run_dir(C) / "state" / "audit_log.jsonl").read_text().splitlines():
            self.assertNotIn("dispatch", json.loads(line).get("event_type", ""))

    def test_native_fail_closed_paths_keep_their_codes(self):
        sc = self.scenario()
        unknown = self.ok("evaluate", order_req(sc, listing="fixture:NSE:CASH:EQ:NOSUCH"))
        self.assertEqual((unknown["decision"], codes(unknown), unknown["reasons"][0]["rule_id"]),
                         ("DENY", ["ERR_SOURCE_UNAVAILABLE"], "instrument.master_lookup"))
        mismatch = self.ok("evaluate", order_req(sc, broker="upstox"))                      # zerodha grant, upstox order
        self.assertEqual(codes(mismatch), ["ERR_AUTH_INVALID"])
        self.assertIn("auth broker zerodha does not match order broker upstox", mismatch["reasons"][0]["message"])
        nolimit = self.ok("evaluate", order_req(sc, limit=None))                            # LIMIT without a price
        self.assertEqual((nolimit["decision"], codes(nolimit), nolimit["native"]["http_status"]), ("DENY", ["ERR_INVALID_INPUT"], 400))
        self.assertEqual(nolimit["reasons"][0]["rule_id"], "input.schema_validation")
        big = self.ok("evaluate", order_req(sc, qty=3000, limit=12350))                     # Rs 3.7 lakh > native Rs 2.5 lakh ceiling
        self.assertEqual((codes(big), big["reasons"][0]["rule_id"]), (["ERR_PERMISSION_DENIED"], "risk.max_notional"))
        bad_type = self.ok("evaluate", order_req(sc, order_type="ICEBERG"))
        self.assertEqual(codes(bad_type), ["ERR_INVALID_INPUT"])

    def test_invalid_requests_are_rejected_by_the_adapter(self):
        sc = self.scenario()
        self.err("evaluate", {}, "INVALID_INPUT")
        bad = order_req(sc)
        bad["as_of"] = "2026-11-27T09:15:00+05:30"
        self.err("evaluate", bad, "INVALID_INPUT")
        bad = order_req(sc)
        del bad["grant"]
        self.err("evaluate", bad, "INVALID_INPUT")
        bad = order_req(sc)
        bad["grant"] = grant(sc, "grant_upstox_main")                                       # grant for another account
        self.err("evaluate", bad, "INVALID_INPUT")
        bad = order_req(sc, exchange="BSE")                                                 # exchange does not match the listing
        self.err("evaluate", bad, "INVALID_INPUT")
        bad = order_req(sc, limit=123.5)
        self.err("evaluate", bad, "INVALID_INPUT")
        bad = order_req(sc, product="CNC")
        self.err("evaluate", bad, "INVALID_INPUT")
        self.err("kill_switch", {"active": "yes", "reason": "x", "actor": "y"}, "INVALID_INPUT")
        self.err("kill_switch", {"active": True}, "INVALID_INPUT")

    def test_daemon_down_is_unavailable_and_mode_is_enforced(self):
        sc = self.scenario()
        self.err("evaluate", order_req(sc), "DENIED", env={"TRADING_MODE": "live"})
        self.err("evaluate", order_req(sc), "DENIED", env={"TRADING_MODE": "sandbox"})
        self.ok("stop")
        try:
            self.err("evaluate", order_req(sc), "UNAVAILABLE")
            self.err("health", {}, "UNAVAILABLE")
            self.err("kill_switch", {"active": True, "reason": "x", "actor": "y"}, "UNAVAILABLE")
        finally:
            self.ok("start")
        self.assertEqual(self.ok("health")["status"], "ok")
