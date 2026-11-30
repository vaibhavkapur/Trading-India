import copy
import datetime
import decimal
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402

C = "trade-settlement-reconciliation"
DAY = "2026-11-27"
NSE, BSE = "fixture:NSE:CASH:EQ:FIXCO", "fixture:BSE:CASH:A:FIXCO"
D = decimal.Decimal


def micro(d) -> str:
    return format(D(d).quantize(D("0.0001")), "f")


def charges(**kw) -> list:
    return [{"name": k, "amount_micro_inr": micro(v)} for k, v in kw.items()]


def trade(tid, acct="acct_zerodha_main", broker="zerodha", listing=NSE, side="BUY", qty=10, px=12345, at="2026-11-27T04:00:00Z", ch=None):
    return {"trade_id": tid, "order_id": "ord_" + tid, "account_ref": acct, "broker": broker, "listing_id": listing, "side": side,
            "quantity": qty, "price_paise": px, "executed_at": at,
            "charges": ch if ch is not None else charges(stt="1.2300", exchange_txn="0.0400", stamp_duty="0.1900", gst="0.0100")}


def line_for(t, **over):
    ln = {"trade_id": t["trade_id"], "listing_id": t["listing_id"], "side": t["side"], "quantity": t["quantity"],
          "price_micro_inr": lib.paise_to_inr(t["price_paise"], 4), "charges": copy.deepcopy(t["charges"])}
    ln.update(over)
    return ln


def note(no, lines, acct="acct_zerodha_main", broker="zerodha", date=DAY):
    return {"contract_note_no": no, "broker": broker, "account_ref": acct, "trade_date": date, "lines": lines}


def total(ch) -> D:
    return sum((D(c["amount_micro_inr"]) for c in ch), D(0))


def next_settlement_day(sc, trade_date: str) -> str:
    """T+1 skipping weekends and scenario holidays, computed without the component."""
    holidays = set(sc.json("calendar.json")["synthetic_holidays"])
    d = datetime.date.fromisoformat(trade_date) + datetime.timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in holidays:
        d += datetime.timedelta(days=1)
    return d.isoformat()


class Base(AdapterTestCase):
    component = C

    def rec(self, trades, notes, cash=None, as_of=DAY, **extra):
        return self.ok("reconcile", {"as_of_date": as_of, "trades": trades, "contract_notes": notes, "cash_ledger": cash or [], **extra})


class ContractTest(Base):
    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.trade-settlement-reconciliation/v1")
        h = self.ok("health")
        self.assertEqual(h["status"], "ok")
        self.assertEqual((h["native"]["schema_version"], h["native"]["calendar_version"], h["native"]["execution_mode"]),
                         ("v1.0.0", "IATP-cal-fixture-2026-11-01", "fixture"))
        caps = self.ok("capabilities")
        self.assertEqual((caps["reads"], caps["writes"]), (["reconcile"], []))
        self.assertEqual(self.ok("selftest")["cases"], 0)

    def test_result_shape_and_every_case_validates(self):
        t1, t2 = trade("trd_a"), trade("trd_b", side="SELL", qty=4, px=12400)
        bad = line_for(t1)
        bad["charges"][0]["amount_micro_inr"] = "1.2500"
        r = self.rec([t1, t2], [note("CN-A", [bad])])
        self.assertEqual(sorted(r), ["limitations", "manifest", "research_only", "result"])
        self.assertEqual(sorted(r["result"]), ["cases", "matched", "native", "summary"])
        self.assertEqual(r["manifest"]["result_hash"], lib.canon.hash_value(r["result"]))
        self.assertEqual(r["manifest"]["native_schema"], "v1.0.0")
        self.assertIn("breaks[].created_at_utc", r["manifest"]["wall_clock_fields_excluded"])
        self.assertEqual(len(r["result"]["cases"]), 2)
        for c in r["result"]["cases"]:
            self.assertValid("platform.reconciliation_case/v1", c)
            self.assertEqual((c["mode"], c["workspace_id"], c["status"], c["review_history"]), ("fixture", "ws_demo", "open", []))
            self.assertEqual(c["cutoff"], "2026-11-27T18:29:59Z")          # end of the as-of date in IST
            self.assertEqual(c["opened_at"], c["cutoff"])
            self.assertIs(c["evidence"]["corrected"], False)
            self.assertEqual(c["case_id"], "case_" + c["evidence"]["native_break_id"])
        self.assertEqual(r["result"]["summary"]["corrections_applied"], 0)
        self.assertIn("nothing is corrected", " ".join(r["limitations"]))

    def test_units_are_exact_at_ten_thousandths_of_a_rupee(self):
        t = trade("trd_px", px=12345)
        r = self.rec([t], [note("CN-PX", [line_for(t)])])["result"]
        m = r["matched"][0]
        self.assertEqual((m["price_micro_inr"], m["matched_quantity"], m["trade_quantity"], m["contract_quantity"]), ("123.4500", 10, 10, 10))
        self.assertEqual(m["fee_variance_micro_inr"], "0.0000")
        self.assertEqual(r["cases"], [])
        # one ten-thousandth of a rupee on the price is not rounded away: the native engine refuses the exact match
        off = self.rec([t], [note("CN-PX", [line_for(t, price_micro_inr="123.4501")])])["result"]
        self.assertEqual(off["matched"], [])
        self.assertEqual(len(off["cases"]), 1)
        ev = off["cases"][0]["evidence"]
        self.assertEqual(off["cases"][0]["category"], "PRICE_MISMATCH")
        self.assertEqual((ev["expected_micro_inr"], ev["observed_micro_inr"], ev["variance_micro_inr"], ev["tolerance_micro_inr"]),
                         ("123.4500", "123.4501", "0.0001", "0.0000"))
        self.assertEqual((ev["expected_quantity"], ev["observed_quantity"]), (10, 10))


class ScenarioTest(Base):
    def setUp(self):
        self.t1 = trade("trd_z1")                                                         # zerodha NSE BUY 10 @ 123.45
        self.t2 = trade("trd_z2", listing=BSE, side="SELL", qty=5, px=12350,
                        ch=charges(stt="0.6200", exchange_txn="0.0200", dp_charges="15.8000", gst="2.8500"))
        self.t3 = trade("trd_u1", acct="acct_upstox_main", broker="upstox", qty=7, px=12340, ch=charges(brokerage="20.0000", gst="3.6000"))

    def identical_notes(self):
        return [note("CN-Z-1", [line_for(self.t1), line_for(self.t2)]),
                note("CN-U-1", [line_for(self.t3)], acct="acct_upstox_main", broker="upstox")]

    def test_statement_identical_to_the_trades_has_zero_cases(self):
        r = self.rec([self.t1, self.t2, self.t3], self.identical_notes())["result"]
        self.assertEqual(r["cases"], [])
        self.assertEqual(r["summary"]["total_cases"], 0)
        self.assertEqual((r["summary"]["trades_evaluated"], r["summary"]["contract_lines_evaluated"], r["summary"]["exact_matches"]), (3, 3, 3))
        got = {m["trade_ids"][0]: m for m in r["matched"]}
        self.assertEqual(sorted(got), ["trd_u1", "trd_z1", "trd_z2"])
        self.assertEqual((got["trd_z2"]["listing_id"], got["trd_z2"]["side"], got["trd_z2"]["price_micro_inr"], got["trd_z2"]["match_type"]),
                         (BSE, "SELL", "123.5000", "EXACT"))
        self.assertEqual(got["trd_u1"]["account_ref"], "acct_upstox_main")
        self.assertEqual(got["trd_z1"]["contract_note_lines"], [{"contract_note_no": "CN-Z-1", "line_no": 1}])
        # obligations: net funds worked out by hand; due date = T+1 over the scenario calendar; still pending on the trade date
        due = next_settlement_day(self.scenario(), DAY)
        self.assertEqual(due, "2026-11-30")
        ob = {(o["account_ref"], o["listing_id"]): o for o in r["summary"]["obligations"]}
        buy = -(D("1234.5000") + total(self.t1["charges"]))
        sell = D("617.5000") - total(self.t2["charges"])
        self.assertEqual(ob[("acct_zerodha_main", NSE)]["funds_obligation_micro_inr"], micro(buy))
        self.assertEqual(ob[("acct_zerodha_main", BSE)]["funds_obligation_micro_inr"], micro(sell))
        self.assertEqual({o["due_date"] for o in ob.values()}, {due})
        self.assertEqual({o["status"] for o in ob.values()}, {"PENDING"})

    def test_identical_statement_with_matching_cash_ledger_settles_with_zero_cases(self):
        z_net = -(D("1234.5000") + total(self.t1["charges"])) + (D("617.5000") - total(self.t2["charges"]))
        u_net = -(D("863.8000") + total(self.t3["charges"]))
        cash = [{"entry_id": "csh_z1", "broker": "zerodha", "account_ref": "acct_zerodha_main", "posting_date": "2026-11-30", "value_date": "2026-11-30",
                 "category": "TRADE_DEBIT", "debit_micro_inr": micro(-z_net), "reference_id": "CN-Z-1", "description": "net settlement"},
                {"entry_id": "csh_u1", "broker": "upstox", "account_ref": "acct_upstox_main", "posting_date": "2026-11-30", "value_date": "2026-11-30",
                 "category": "TRADE_DEBIT", "debit_micro_inr": micro(-u_net), "reference_id": "CN-U-1"}]
        r = self.rec([self.t1, self.t2, self.t3], self.identical_notes(), cash, as_of="2026-12-01")["result"]
        self.assertEqual(r["cases"], [])
        self.assertEqual({o["status"] for o in r["summary"]["obligations"]}, {"SETTLED"})
        bal = {b["account_ref"]: b for b in r["summary"]["balances"]}
        self.assertEqual(bal["acct_zerodha_main"]["settled_cash_balance_micro_inr"], micro(z_net))
        self.assertEqual(bal["acct_upstox_main"]["settled_cash_balance_micro_inr"], micro(u_net))
        # the same statement without the ledger, after the due date, is a native cash break (not silently fine)
        late = self.rec([self.t1, self.t2, self.t3], self.identical_notes(), [], as_of="2026-12-01")["result"]
        self.assertEqual(sorted(c["category"] for c in late["cases"]), ["CASH_LEDGER_MISMATCH", "CASH_LEDGER_MISMATCH"])
        z = next(c for c in late["cases"] if c["evidence"]["account_ref"] == "acct_zerodha_main")
        self.assertEqual((z["evidence"]["expected_micro_inr"], z["evidence"]["observed_micro_inr"]), (micro(z_net), None))
        # and a ledger posting that is 1 rupee short is a mismatch with the exact variance
        cash[0]["debit_micro_inr"] = micro(-z_net - 1)
        short = self.rec([self.t1, self.t2, self.t3], self.identical_notes(), cash, as_of="2026-12-01")["result"]
        self.assertEqual([c["category"] for c in short["cases"]], ["CASH_LEDGER_MISMATCH"])
        ev = short["cases"][0]["evidence"]
        self.assertEqual((ev["expected_micro_inr"], ev["observed_micro_inr"], ev["variance_micro_inr"]), (micro(z_net), micro(z_net + 1), "1.0000"))
        self.assertIn({"kind": "cash_ledger_entry", "id": "csh_z1", "hash": lib.canon.hash_value(cash[0])}, short["cases"][0]["sources"])

    def test_fee_rounding_difference_on_one_charge_is_exactly_one_case(self):
        notes = self.identical_notes()
        stt = notes[0]["lines"][0]["charges"][0]
        self.assertEqual((stt["name"], stt["amount_micro_inr"]), ("stt", "1.2300"))
        stt["amount_micro_inr"] = "1.2600"                                              # 3 paise more STT on the note
        r = self.rec([self.t1, self.t2, self.t3], notes)["result"]
        self.assertEqual(len(r["cases"]), 1)
        c = r["cases"][0]
        self.assertValid("platform.reconciliation_case/v1", c)
        self.assertEqual((c["category"], c["severity"], c["evidence"]["native_severity"]), ("FEE_ROUNDING_DIFF", "warning", "LOW"))
        want_trade = total(self.t1["charges"])
        ev = c["evidence"]
        self.assertEqual(micro(want_trade), "1.4700")
        self.assertEqual((ev["expected_micro_inr"], ev["observed_micro_inr"], ev["variance_micro_inr"], ev["tolerance_micro_inr"]),
                         ("1.4700", "1.5000", "0.0300", "0.0500"))
        self.assertEqual((ev["listing_id"], ev["account_ref"], ev["broker"], ev["trade_date"]), (NSE, "acct_zerodha_main", "zerodha", DAY))
        refs = {(s["kind"], s["id"]): s["hash"] for s in c["sources"]}
        self.assertEqual(refs[("trade", "trd_z1")], lib.canon.hash_value(self.t1))
        self.assertIn(("contract_note_line", "CN-Z-1#1"), refs)
        self.assertEqual(ev["trade_charges"], [{"trade_id": "trd_z1", "charges": self.t1["charges"]}])
        self.assertEqual(ev["contract_note_charges"][0]["charges"][0], {"name": "stt", "amount_micro_inr": "1.2600"})
        # the pair still matched (nothing was corrected or dropped) and carries the variance
        m = next(x for x in r["matched"] if x["trade_ids"] == ["trd_z1"])
        self.assertEqual((m["match_type"], m["fee_variance_micro_inr"]), ("BOUNDED_FEE_ROUNDING", "0.0300"))
        self.assertEqual(len(r["matched"]), 3)
        # beyond the native 5 paise tolerance it is the native mismatch category instead
        stt["amount_micro_inr"] = "1.7300"
        big = self.rec([self.t1, self.t2, self.t3], notes)["result"]["cases"]
        self.assertEqual([(x["category"], x["severity"], x["evidence"]["variance_micro_inr"]) for x in big], [("FEE_MISMATCH", "critical", "0.5000")])

    def test_missing_and_extra_trades_are_the_native_unmatched_categories(self):
        extra = {"listing_id": NSE, "side": "SELL", "quantity": 3, "price_micro_inr": "124.0000", "charges": charges(stt="0.3700")}
        notes = [note("CN-Z-1", [line_for(self.t1), extra]),                           # t2 missing from the note, one extra line
                 note("CN-U-1", [line_for(self.t3)], acct="acct_upstox_main", broker="upstox")]
        r = self.rec([self.t1, self.t2, self.t3], notes)["result"]
        cats = {c["category"]: c for c in r["cases"]}
        self.assertEqual(sorted(cats), ["UNMATCHED_CONTRACT_NOTE", "UNMATCHED_TRADE"])
        ut, uc = cats["UNMATCHED_TRADE"], cats["UNMATCHED_CONTRACT_NOTE"]
        self.assertEqual((ut["severity"], ut["evidence"]["listing_id"], ut["evidence"]["expected_quantity"], ut["evidence"]["observed_quantity"]),
                         ("critical", BSE, 5, 0))
        self.assertEqual((ut["evidence"]["expected_micro_inr"], ut["evidence"]["observed_micro_inr"]), ("617.5000", None))   # 5 x 123.50
        self.assertEqual([(s["kind"], s["id"]) for s in ut["sources"]][0], ("trade", "trd_z2"))
        self.assertEqual((uc["evidence"]["expected_quantity"], uc["evidence"]["observed_quantity"], uc["evidence"]["observed_micro_inr"]),
                         (0, 3, "372.0000"))                                                                                # 3 x 124.00
        self.assertEqual([(s["kind"], s["id"]) for s in uc["sources"]][0], ("contract_note_line", "CN-Z-1#2"))
        self.assertEqual(sorted(m["trade_ids"][0] for m in r["matched"]), ["trd_u1", "trd_z1"])
        self.assertEqual(r["summary"]["cases_by_category"], {"UNMATCHED_CONTRACT_NOTE": 1, "UNMATCHED_TRADE": 1})

    def test_partial_quantity_is_a_native_partial_match(self):
        r = self.rec([self.t1], [note("CN-Z-1", [line_for(self.t1, quantity=6)])])["result"]
        self.assertEqual([c["category"] for c in r["cases"]], ["PARTIAL_MATCH"])
        ev = r["cases"][0]["evidence"]
        self.assertEqual((ev["expected_quantity"], ev["observed_quantity"], ev["expected_micro_inr"], ev["observed_micro_inr"], ev["variance_micro_inr"]),
                         (10, 6, "1234.5000", "740.7000", "-493.8000"))
        self.assertEqual((r["matched"][0]["match_type"], r["matched"][0]["matched_quantity"]), ("PARTIAL", 6))

    def test_rerun_on_the_same_inputs_gives_the_same_cases(self):
        notes = self.identical_notes()
        notes[0]["lines"][0]["charges"][0]["amount_micro_inr"] = "1.2600"
        notes[0]["lines"].pop()
        a = self.rec([self.t1, self.t2, self.t3], notes)
        b = self.rec([self.t1, self.t2, self.t3], notes)
        self.assertEqual(len(a["result"]["cases"]), 2)
        self.assertEqual(a["result"]["cases"], b["result"]["cases"])
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual(a["manifest"]["data_manifest_hash"], b["manifest"]["data_manifest_hash"])
        self.assertEqual([x["run_id"] for x in a["result"]["native"]["runs"]], [x["run_id"] for x in b["result"]["native"]["runs"]])

    def test_accounts_at_the_same_broker_are_not_mixed(self):
        # same broker, same listing, quantity and price: the trade is in ws_demo's account, the note line in ws_other's
        t = trade("trd_mine")
        other = note("CN-O-1", [line_for(t, trade_id=None)], acct="acct_other_zerodha")
        del other["lines"][0]["trade_id"]
        r = self.rec([t], [other])["result"]
        self.assertEqual(r["matched"], [])
        got = {c["category"]: (c["workspace_id"], c["evidence"]["account_ref"]) for c in r["cases"]}
        self.assertEqual(got, {"UNMATCHED_TRADE": ("ws_demo", "acct_zerodha_main"), "UNMATCHED_CONTRACT_NOTE": ("ws_other", "acct_other_zerodha")})
        self.assertEqual(len(r["native"]["runs"]), 2)

    def test_trade_date_is_the_ist_date_of_execution(self):
        late = trade("trd_late", at="2026-11-26T19:00:00Z")                              # 00:30 IST on the 27th
        r = self.rec([late], [note("CN-L", [line_for(late)], date=DAY)])["result"]
        self.assertEqual((len(r["matched"]), r["matched"][0]["trade_date"], r["cases"]), (1, DAY, []))

    def test_projection_is_idempotent_and_follows_the_scenario_calendar(self):
        a, b = self.ok("project"), self.ok("project")
        self.assertEqual(a["input_files"], b["input_files"])
        self.assertEqual(a["scenario_manifest_hash"], self.scenario().manifest_hash)
        self.assertEqual(a["listing_to_native"][BSE], {"exchange": "BSE", "segment": "EQ", "symbol": "FIXCO", "isin": "INE000F01003"})
        # 2026-11-10 is a scenario holiday: a trade on Monday the 9th is due on Wednesday the 11th
        t = trade("trd_h", at="2026-11-09T05:00:00Z")
        r = self.rec([t], [note("CN-H", [line_for(t)], date="2026-11-09")], as_of="2026-11-09")["result"]
        o = r["summary"]["obligations"][0]
        self.assertEqual((o["nominal_due_date"], o["due_date"]), ("2026-11-10", next_settlement_day(self.scenario(), "2026-11-09")))
        self.assertEqual(o["due_date"], "2026-11-11")


class ErrorPathTest(Base):
    def test_native_errors_are_surfaced_with_their_code(self):
        t = trade("trd_far", at="2027-01-05T04:00:00Z")
        e = self.err("reconcile", {"as_of_date": "2027-01-06", "trades": [t], "contract_notes": [note("CN-F", [line_for(t)], date="2027-01-05")]}, "STALE")
        self.assertEqual(e["native"]["native_code"], "STALE_INPUT")
        t = trade("trd_pii")
        cash = [{"entry_id": "csh_p", "broker": "zerodha", "account_ref": "acct_zerodha_main", "posting_date": DAY, "value_date": DAY,
                 "category": "CHARGES", "debit_micro_inr": "1.0000", "description": "write to ops@example.com"}]
        e = self.err("reconcile", {"as_of_date": DAY, "trades": [t], "contract_notes": [], "cash_ledger": cash}, "DENIED")
        self.assertEqual(e["native"]["native_code"], "REDACTION_VIOLATION")

    def test_invalid_requests_are_rejected(self):
        t = trade("trd_x")
        ok_note = note("CN-X", [line_for(t)])
        self.err("reconcile", {"trades": [t], "contract_notes": [ok_note]}, "INVALID_INPUT")                       # no as_of_date: no built-in default
        self.err("reconcile", {"as_of_date": "2026-13-45", "trades": [t], "contract_notes": [ok_note]}, "INVALID_INPUT")
        self.err("reconcile", {"as_of_date": DAY, "trades": [], "contract_notes": [], "cash_ledger": []}, "INVALID_INPUT")
        self.err("reconcile", {"as_of_date": DAY, "trades": [dict(t, price_paise=123.45)], "contract_notes": [ok_note]}, "INVALID_INPUT")   # float
        self.err("reconcile", {"as_of_date": DAY, "trades": [dict(t, quantity=0)], "contract_notes": [ok_note]}, "INVALID_INPUT")
        self.err("reconcile", {"as_of_date": DAY, "trades": [dict(t, listing_id="fixture:NSE:CASH:EQ:NOSUCH")], "contract_notes": [ok_note]}, "INVALID_INPUT")
        self.err("reconcile", {"as_of_date": DAY, "trades": [t, t], "contract_notes": [ok_note]}, "INVALID_INPUT")  # duplicate trade id
        fine = note("CN-X", [line_for(t, price_micro_inr="123.45001")])
        self.err("reconcile", {"as_of_date": DAY, "trades": [t], "contract_notes": [fine]}, "INVALID_INPUT")        # finer than 10^-4
        unknown = trade("trd_y", acct="acct_not_in_scenario")
        self.err("reconcile", {"as_of_date": DAY, "trades": [unknown], "contract_notes": []}, "INVALID_INPUT")      # no workspace known
        r = self.ok("reconcile", {"as_of_date": DAY, "trades": [unknown], "contract_notes": [], "workspace_id": "ws_demo"})
        self.assertEqual(r["result"]["cases"][0]["workspace_id"], "ws_demo")

    def test_write_paths_and_other_modes_are_unreachable(self):
        t = trade("trd_m")
        req = {"as_of_date": DAY, "trades": [t], "contract_notes": [note("CN-M", [line_for(t)])]}
        self.err("reconcile", req, "DENIED", env={"TRADING_MODE": "live_read_only"})
        for op in ("review", "serve", "balancing_trade", "export", "start"):
            self.err(op, {}, "UNSUPPORTED")
        self.err("reconcile", dict(req, store="postgres"), "INVALID_INPUT")
        self.err("reconcile", dict(req, mode="live_read_only"), "INVALID_INPUT")
        # a paper-mode call is stamped paper by the component, never anything broader
        r = self.ok("reconcile", req, env={"TRADING_MODE": "paper"})
        self.assertEqual([x["execution_mode"] for x in r["result"]["native"]["runs"]], ["paper"])
        # the adapter leaves no store behind: nothing persists between calls
        work = lib.run_dir(C) / "work"
        self.assertEqual([p.name for p in work.iterdir()] if work.exists() else [], [])
