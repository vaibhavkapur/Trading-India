import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, call, lib  # noqa: E402

C = "multi-broker-mcp-gateway"
DEMO = ["acct_zerodha_main", "acct_upstox_main", "acct_groww_main", "acct_dhan_main"]
READ_TOOLS = ["get_funds", "get_holdings", "get_positions", "get_quotes"]
AS_OF, NOW = "2026-11-27T03:40:00Z", "2026-11-27T03:45:00Z"


class Base(AdapterTestCase):
    component = C

    def accounts(self):
        return {a["account_ref"]: a for a in self.scenario().json("accounts.json")["accounts"]}

    def tool(self, tool, refs, **extra):
        return self.ok("call_tool", dict({"tool": tool, "account_refs": refs}, **extra))


class ContractTest(Base):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.multi-broker-mcp-gateway/v1")
        h = self.ok("health")
        self.assertEqual((h["status"], h["native"]["server"], h["native"]["protocol_version"], h["fixture_now"]),
                         ("ok", {"name": "indian-multi-broker", "version": "0.1.0"}, "2025-06-18", self.scenario().clock_start))
        caps = self.ok("capabilities")
        self.assertEqual((caps["writes"], sorted(caps["tools"])), ([], READ_TOOLS))
        self.assertEqual(caps["native"]["accounts"]["acct_dhan_main"], ["funds", "holdings", "quotes"])
        self.assertEqual(caps["native"]["accounts"]["acct_other_zerodha"], [])

    def test_tools_list_is_exactly_the_four_read_tools(self):
        tools = self.ok("list_tools")["tools"]
        self.assertEqual(sorted(t["name"] for t in tools), READ_TOOLS)
        self.assertEqual(len(tools), 4)
        for t in tools:
            self.assertIs(t["read_only"], True, t)
        self.assertEqual([t["name"] for t in tools if any(w in t["name"] for w in ("order", "place", "cancel", "modify", "transfer"))], [])

    def test_server_runs_from_a_private_copy_next_to_the_projected_fixture(self):
        rd = lib.run_dir(C)
        proj = json.loads((rd / "projection.json").read_text())
        self.assertFalse((rd / "gateway").is_symlink())
        # the gateway runs from a projected copy, never from inside the component's own source directory
        self.assertNotIn(str((lib.sibling_root() / C).resolve()) + "/", str((rd / "gateway").resolve()) + "/")
        self.assertEqual(sorted(proj["input_files"]), ["fixtures/portfolio-v1.json"] + ["gateway/%s.py" % m for m in
                         ("__init__", "config", "domain", "fixtures", "kite", "server", "service")])
        for name in ("server.py", "fixtures.py", "service.py", "domain.py", "config.py"):   # unmodified component code
            self.assertEqual(proj["input_files"]["gateway/" + name], lib.file_sha256(lib.sibling_root() / C / "gateway" / name))
        fixture = json.loads((rd / "fixtures" / "portfolio-v1.json").read_text())
        self.assertEqual((fixture["schema_version"], fixture["now"]), ("fixture/v1", NOW))
        self.assertEqual(sorted(a["ref"] for a in fixture["accounts"]),
                         sorted("%s:%s" % (a["broker"], r) for r, a in self.accounts().items()))
        self.assertEqual({g["principal"] for g in fixture["grants"]}, {"demo-reader"})
        self.assertNotIn("zerodha:acct_other_zerodha", [g["account"] for g in fixture["grants"]])
        z = [a for a in fixture["accounts"] if a["ref"] == "zerodha:acct_zerodha_main"][0]
        self.assertEqual(z["datasets"]["holdings"][0], {"instrument": "im1:NSE:CASH:EQ:sym-FIXCO:::", "quantity_shares": 200, "average_price_inr": "118.50"})
        self.assertEqual(z["datasets"]["funds"], [{"available_cash_inr": "250000.00"}])

    def test_call_tool_result_shape_and_units(self):
        res = self.tool("get_funds", ["acct_groww_main"])
        self.assertEqual(sorted(res), ["native", "partial", "results", "tool"])
        self.assertIs(res["partial"], False)
        r = res["results"][0]
        self.assertEqual(sorted(r), ["account_ref", "age_seconds", "as_of", "broker", "effective_date", "error", "ingested_at",
                                     "native_account", "observed_at", "rows", "source", "view"])
        self.assertEqual((r["account_ref"], r["broker"], r["as_of"], r["error"], r["rows"]),
                         ("acct_groww_main", "groww", AS_OF, None, [{"available_paise": 5000000}]))
        self.assertIsInstance(r["rows"][0]["available_paise"], int)

    def test_portfolio_is_a_valid_portfolio_snapshot(self):
        for ref in DEMO:
            snap = self.ok("portfolio", {"account_ref": ref})["snapshot"]
            self.assertValid("platform.portfolio_snapshot/v1", snap)
            self.assertEqual((snap["schema_version"], snap["account_ref"], snap["workspace_id"], snap["mode"], snap["data_rights"]),
                             ("platform.portfolio_snapshot/v1", ref, "ws_demo", "fixture", "synthetic"))
            self.assertEqual(snap["source"], {"component": C, "broker": self.accounts()[ref]["broker"], "native_schema": "response/v1"})


class ScenarioTest(Base):
    def test_holdings_of_the_four_demo_accounts_equal_the_scenario_in_paise(self):
        res = self.tool("get_holdings", DEMO)
        self.assertIs(res["partial"], False)
        self.assertEqual(res["native"]["calls"], 1)                     # one native multi-account call
        self.assertEqual([r["account_ref"] for r in res["results"]], DEMO)
        accounts = self.accounts()
        rows = 0
        for r in res["results"]:
            want = [{"listing_id": h["listing_id"], "isin": h["isin"], "quantity": h["quantity"], "avg_cost_paise": h["avg_cost_paise"],
                     "cost_basis_available": h["cost_basis_available"]} for h in accounts[r["account_ref"]]["holdings"]]
            got = [{k: row[k] for k in ("listing_id", "isin", "quantity", "avg_cost_paise", "cost_basis_available")} for row in r["rows"]]
            self.assertEqual(got, want, r["account_ref"])
            self.assertEqual((r["broker"], r["error"], r["source"]), (accounts[r["account_ref"]]["broker"], None, "fixture." + r["broker"]))
            rows += len(got)
        self.assertEqual(rows, 7)
        z = res["results"][0]["rows"][0]
        self.assertEqual((z["listing_id"], z["quantity"], z["avg_cost_paise"], z["native_instrument"]),
                         ("fixture:NSE:CASH:EQ:FIXCO", 200, 11850, "im1:NSE:CASH:EQ:sym-FIXCO:::"))
        d = res["results"][3]["rows"][0]   # BSE series A survives the native EQ-only id
        self.assertEqual((d["listing_id"], d["native_instrument"]), ("fixture:BSE:CASH:A:FIXCO", "im1:BSE:CASH:EQ:sym-FIXCO:::"))

    def test_funds_of_the_four_demo_accounts_equal_the_scenario_in_paise(self):
        res = self.tool("get_funds", DEMO)
        self.assertIs(res["partial"], False)
        got = {r["account_ref"]: r["rows"] for r in res["results"]}
        self.assertEqual(got, {ref: [{"available_paise": self.accounts()[ref]["opening_cash_paise"]}] for ref in DEMO})
        self.assertEqual(got["acct_zerodha_main"], [{"available_paise": 25000000}])

    def test_missing_cost_basis_stays_null(self):
        rows = {r["listing_id"]: r for r in self.tool("get_holdings", ["acct_upstox_main"])["results"][0]["rows"]}
        steel = rows["fixture:NSE:CASH:EQ:DEMOSTEEL"]
        self.assertIsNone(steel["avg_cost_paise"])
        self.assertIs(steel["cost_basis_available"], False)
        self.assertEqual(steel["quantity"], 300)
        self.assertEqual(rows["fixture:NSE:CASH:EQ:FIXCO"]["avg_cost_paise"], 12100)
        snap = self.ok("portfolio", {"account_ref": "acct_upstox_main"})["snapshot"]
        h = {x["listing_id"]: x for x in snap["holdings"]}["fixture:NSE:CASH:EQ:DEMOSTEEL"]
        self.assertEqual((h["avg_cost_paise"], h["cost_basis_available"], h["quantity"]), (None, False, 300))

    def test_revoked_and_ungranted_accounts_are_per_account_errors_not_omissions(self):
        refs = ["acct_zerodha_main", "acct_groww_closed", "acct_other_zerodha", "acct_groww_main"]
        res = self.tool("get_holdings", refs)
        self.assertIs(res["partial"], True)
        self.assertEqual([r["account_ref"] for r in res["results"]], refs)        # nothing omitted, order kept
        by = {r["account_ref"]: r for r in res["results"]}
        for ref in ("acct_groww_closed", "acct_other_zerodha"):                   # revoked grant; other workspace (no consent)
            self.assertEqual(by[ref]["error"], {"code": "DENIED", "native_code": "PERMISSION_DENIED", "scope": "account"})
            self.assertEqual((by[ref]["rows"], by[ref]["as_of"]), ([], None))
        self.assertIsNone(by["acct_zerodha_main"]["error"])
        self.assertEqual([r["quantity"] for r in by["acct_zerodha_main"]["rows"]], [200, 50])
        self.assertEqual([r["listing_id"] for r in by["acct_groww_main"]["rows"]], ["fixture:BSE:CASH:A:DEMOBANK", "fixture:NSE:CASH:EQ:DEMOTECH"])
        self.assertEqual(res["native"]["calls"], 5)                               # whole-call denial, then one call per account
        # the other workspace holds 75 FIXCO in the fixture; none of it is disclosed
        self.assertNotIn(75, [row.get("quantity") for r in res["results"] for row in r["rows"]])
        alone = self.tool("get_funds", ["acct_groww_closed"])
        self.assertEqual((alone["partial"], alone["results"][0]["error"]["native_code"]), (True, "PERMISSION_DENIED"))

    def test_dhan_positions_are_denied_and_its_portfolio_reports_incomplete_coverage(self):
        self.assertIs(self.accounts()["acct_dhan_main"]["positions_available"], False)
        pos = self.tool("get_positions", ["acct_zerodha_main", "acct_dhan_main"])
        self.assertIs(pos["partial"], True)
        self.assertEqual((pos["results"][0]["error"], pos["results"][0]["rows"]), (None, []))
        self.assertEqual(pos["results"][1]["error"]["native_code"], "PERMISSION_DENIED")
        out = self.ok("portfolio", {"account_ref": "acct_dhan_main"})
        snap = out["snapshot"]
        self.assertValid("platform.portfolio_snapshot/v1", snap)
        self.assertEqual(snap["coverage"], {"complete": False, "missing": ["positions"]})
        self.assertEqual(snap["positions"], [])
        self.assertEqual(snap["cash"], {"available_paise": 7500000, "reserved_paise": 0})
        self.assertEqual(snap["holdings"], [{"listing_id": "fixture:BSE:CASH:A:FIXCO", "isin": "INE000F01003", "quantity": 50, "free_quantity": 50,
                                             "pledged_quantity": 0, "avg_cost_paise": 12000, "cost_basis_available": True}])
        self.assertEqual(out["native"]["parts"]["positions"]["error"]["native_code"], "PERMISSION_DENIED")
        self.assertEqual(snap["as_of"], AS_OF)

    def test_complete_portfolio_matches_the_scenario_including_the_joined_pledge_split(self):
        out = self.ok("portfolio", {"account_ref": "acct_zerodha_main"})
        snap = out["snapshot"]
        self.assertEqual(snap["coverage"], {"complete": True, "missing": []})
        self.assertEqual(snap["holdings"], self.accounts()["acct_zerodha_main"]["holdings"])
        fixco = snap["holdings"][0]
        self.assertEqual((fixco["quantity"], fixco["free_quantity"], fixco["pledged_quantity"]), (200, 160, 40))
        self.assertEqual(snap["cash"]["available_paise"], 25000000)
        self.assertIn("holdings[].pledged_quantity", out["native"]["joined_from_scenario"])   # not a native field: declared as joined
        for ref in ("acct_upstox_main", "acct_groww_main"):
            s = self.ok("portfolio", {"account_ref": ref})["snapshot"]
            self.assertEqual((s["holdings"], s["coverage"]["complete"], s["cash"]["available_paise"]),
                             (self.accounts()[ref]["holdings"], True, self.accounts()[ref]["opening_cash_paise"]))

    def test_quotes_carry_provenance_and_age(self):
        res = self.tool("get_quotes", ["acct_zerodha_main", "acct_dhan_main"])
        self.assertIs(res["partial"], False)
        ref_price = {s["isin"]: s["reference_price_paise"] for s in self.scenario().json("instruments.json")["securities"]}
        want = {l["listing_id"]: ref_price[l["isin"]] for l in self.scenario().listings()}
        self.assertEqual(len(want), 6)
        for r, broker in zip(res["results"], ("zerodha", "dhan")):
            self.assertEqual({row["listing_id"]: row["last_paise"] for row in r["rows"]}, want)
            self.assertEqual((r["source"], r["native_account"]), ("fixture." + broker, "%s:%s" % (broker, r["account_ref"])))
            self.assertEqual((r["as_of"], r["observed_at"], r["ingested_at"], r["effective_date"]), (AS_OF, AS_OF, NOW, "2026-11-27"))
            self.assertEqual(r["age_seconds"], 300)       # 03:45:00 - 03:40:00, computed here independently
        self.assertEqual(want["fixture:NSE:CASH:EQ:FIXCO"], 12345)
        # the component enforces the age bound itself
        stale = self.tool("get_quotes", ["acct_zerodha_main"], max_age_seconds=299)
        self.assertEqual((stale["partial"], stale["results"][0]["rows"]), (True, []))
        self.assertEqual(stale["results"][0]["error"], {"code": "STALE", "native_code": "STALE_INPUT", "scope": "account"})
        self.assertEqual((stale["results"][0]["as_of"], stale["results"][0]["age_seconds"]), (AS_OF, 300))
        fresh = self.tool("get_quotes", ["acct_zerodha_main"], max_age_seconds=300)
        self.assertEqual((fresh["partial"], len(fresh["results"][0]["rows"])), (False, 6))

    def test_projection_is_idempotent(self):
        first = self.ok("project")
        again = self.ok("project")
        self.assertEqual(first["input_files"], again["input_files"])
        self.assertEqual(first["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(again["native_instrument_to_listing"]["im1:BSE:CASH:EQ:sym-DEMOBANK:::"], "fixture:BSE:CASH:A:DEMOBANK")


class ErrorPathTest(Base):
    def test_no_write_tool_is_reachable(self):
        for t in ("place_order", "cancel_order", "move_funds", "get_orders", ""):
            self.err("call_tool", {"tool": t, "account_refs": ["acct_zerodha_main"]}, "INVALID_INPUT")
        st = self.ok("selftest")      # asks the real server for place_order: the component itself has no such tool
        self.assertEqual(st["write_probe"], {"tool": "place_order", "refused": True, "native_code": "UNSUPPORTED_CAPABILITY"})
        self.assertEqual((st["account_ref"], st["available_paise"]), ("acct_dhan_main", 7500000))
        self.err("place_order", {}, "UNSUPPORTED")

    def test_native_whole_call_error_keeps_its_native_code(self):
        e = self.err("call_tool", {"tool": "get_quotes", "account_refs": ["acct_zerodha_main"], "max_age_seconds": 86401}, "INVALID_INPUT")
        self.assertEqual(e["native"], {"native_code": "INVALID_INPUT", "is_error": True, "tool": "get_quotes"})
        e = self.err("portfolio", {"account_ref": "acct_groww_closed"}, "DENIED")          # revoked: nothing readable
        self.assertEqual(e["native"]["parts"], {"holdings": "PERMISSION_DENIED", "funds": "PERMISSION_DENIED", "positions": "PERMISSION_DENIED"})
        e = self.err("portfolio", {"account_ref": "acct_other_zerodha"}, "DENIED")         # other workspace: no consent
        self.assertEqual(e["native"]["native_code"], "PERMISSION_DENIED")

    def test_invalid_requests(self):
        self.err("call_tool", {"tool": "get_funds", "account_refs": ["acct_nope"]}, "NOT_FOUND")
        self.err("call_tool", {"tool": "get_funds", "account_refs": []}, "INVALID_INPUT")
        self.err("call_tool", {"tool": "get_funds"}, "INVALID_INPUT")
        self.err("call_tool", {"tool": "get_funds", "account_refs": ["acct_zerodha_main", "acct_zerodha_main"]}, "INVALID_INPUT")
        self.err("call_tool", {"tool": "get_funds", "account_refs": ["acct_zerodha_main"], "max_age_seconds": "60"}, "INVALID_INPUT")
        self.err("call_tool", {"tool": "get_funds", "account_refs": ["acct_zerodha_main"], "workspace_id": "ws_other"}, "DENIED")
        self.err("portfolio", {}, "INVALID_INPUT")
        self.err("portfolio", {"account_ref": "zerodha:acct_zerodha_main"}, "NOT_FOUND")   # native refs are not accepted

    def test_changed_fixture_is_refused_until_reprojected(self):
        self.addCleanup(lambda: call(C, "project"))
        f = lib.run_dir(C) / "fixtures" / "portfolio-v1.json"
        original = f.read_text()
        f.write_text(original.replace('"250000.00"', '"999999.00"'))
        self.err("call_tool", {"tool": "get_funds", "account_refs": ["acct_zerodha_main"]}, "CONFLICT")
        self.ok("project")
        self.assertEqual(f.read_text(), original)
        self.assertEqual(self.tool("get_funds", ["acct_zerodha_main"])["results"][0]["rows"], [{"available_paise": 25000000}])

    def test_non_fixture_mode_is_refused(self):
        for m in ("live_read_only", "sandbox"):
            self.err("call_tool", {"tool": "get_funds", "account_refs": ["acct_zerodha_main"]}, "DENIED", env={"TRADING_MODE": m})
            self.err("portfolio", {"account_ref": "acct_zerodha_main"}, "DENIED", env={"TRADING_MODE": m})
        # credentials in the caller's environment never reach the child, and it stays in fixture mode
        res = self.tool("get_funds", ["acct_zerodha_main"], env={"KITE_API_KEY": "k", "KITE_ACCESS_TOKEN": "t", "GATEWAY_KITE_FUNDS_CONSENT": "granted"})
        self.assertEqual((res["results"][0]["source"], res["results"][0]["rows"]), ("fixture.zerodha", [{"available_paise": 25000000}]))
