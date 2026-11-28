from support import FixtureCase


class ExecutionTests(FixtureCase):
    def test_cash_example(self):
        t = self.first()
        self.assertEqual([f["price"] for f in t["fills"]], [10000, 5500])
        self.assertEqual([s["cash"] for s in t["settlements"]], [375000, -125000])
        self.assertEqual((t["net_pnl"], t["fees"], t["entry_margin"]), (137350, 150, 750000))

    def test_future_listings_missing_quotes_and_partial_exposure(self):
        r = self.replay()
        for n, code in [(2, "MISSING_QUOTE"), (3, "NO_ELIGIBLE_CONTRACT")]:
            blocked, partial = r["trials"]["spread"][n], r["trials"]["stress"][n]
            self.assertEqual(
                (blocked["entry"], blocked["fills"], blocked["net_pnl"]), ("blocked", [], 0)
            )
            self.assertEqual(blocked["issues"][0]["code"], code)
            self.assertEqual(
                (partial["entry"], partial["filled_lots"], len(partial["settlements"])),
                ("partial", 1, 1),
            )
        self.assertEqual(r["trials"]["spread"][4]["fills"][0]["units"], 30)

    def test_version_effective_but_delayed_then_visible(self):
        old = self.market["contracts"][0]
        revised = {
            **old,
            "id": "revised",
            "effective_at": "2025-02-04T03:00:00Z",
            "lot": 50,
            "ingested_at": "2025-02-04T04:30:01Z",
        }
        self.market["contracts"].append(revised)
        self.market["quotes"].append(
            {**self.market["quotes"][0], "id": "newquote", "version_id": "revised"}
        )
        self.assertEqual(self.first()["fills"][0]["units"], 25)
        self.config["intents"][0]["decision_at"] = "2025-02-04T04:30:01Z"
        self.assertEqual(self.first()["fills"][0]["units"], 50)

    def test_no_future_quote_revision(self):
        q = self.market["quotes"][0]
        self.market["quotes"].append(
            {**q, "id": "later", "ask": 15000, "ingested_at": "2025-02-04T04:30:01Z"}
        )
        self.assertEqual(self.first()["fills"][0]["quote_id"], q["id"])

    def test_age_boundary_and_unknown_fields(self):
        self.config["max_quote_age_seconds"] = 3
        self.assertEqual(self.first()["entry"], "full")
        self.config["max_quote_age_seconds"] = 2
        self.assertEqual(self.first()["issues"][0]["code"], "STALE_INPUT")
        self.config["max_quote_age_seconds"] = 60
        self.market["quotes"][0]["ask_lots"] = None
        self.assertEqual(self.first()["issues"][0]["code"], "UNKNOWN_DEPTH")
        self.market["quotes"][0]["ask"] = None
        self.assertEqual(self.first()["issues"][0]["code"], "INCOMPLETE_SPREAD")

    def test_margin_rollback_and_partial(self):
        self.config["capital"] = 300000
        self.assertEqual(self.first()["fills"], [])
        p = self.first("stress")
        self.assertEqual(
            (p["entry"], p["entry_margin"], p["issues"][0]["code"]),
            ("partial", 0, "INSUFFICIENT_MARGIN"),
        )

    def test_depth_partial_whole_lots(self):
        self.config["intents"][0]["legs"][0]["lots"] = 3
        self.assertEqual(self.first()["entry"], "blocked")
        p = self.first("stress")
        self.assertEqual(
            (p["filled_lots"], p["requested_lots"], p["fills"][0]["price"]), (2, 4, 10010)
        )

    def test_physical_itm_call_and_short_put(self):
        for c in self.market["contracts"][:2]:
            c.update(segment="stock", underlying="STOCK-SYN")
        self.market["contracts"][1].update(right="PE", strike=2320000)
        self.market["fixings"][0]["underlying"] = "STOCK-SYN"
        t = self.first()
        a, b = t["settlements"]
        self.assertEqual((a["method"], a["shares"], a["cash"]), ("physical", 25, -57500000))
        self.assertEqual((b["method"], b["shares"], b["cash"]), ("physical", 25, -58000000))
        self.assertEqual(t["known_cash_change"] + 50 * 2315000, t["net_pnl"])

    def test_worthless_and_at_the_money(self):
        self.market["fixings"][0]["spot"] = 2300000
        self.assertTrue(all(s["economic_value"] == 0 for s in self.first()["settlements"]))

    def test_unresolved_and_early_exit(self):
        self.market["fixings"] = []
        t = self.first()
        self.assertIsNone(t["net_pnl"])
        self.assertEqual(t["issues"][0]["code"], "MISSING_FIXING")
        e = self.first("early")
        self.assertEqual(
            (len(e["fills"]), e["settlements"], e["fees"], e["net_pnl"]), (4, [], 300, -12800)
        )

    def test_early_exit_failure_settles_residual(self):
        self.market["quotes"] = [q for q in self.market["quotes"] if q["id"] != "W1-lower.close"]
        e = self.first("early")
        self.assertEqual(
            (len(e["fills"]), len(e["settlements"]), e["issues"][0]["code"]), (3, 1, "STALE_INPUT")
        )

    def test_fee_rule_at_boundary(self):
        self.config["rules"].append(
            {
                **self.config["rules"][0],
                "effective_at": self.config["intents"][0]["exit_at"],
                "per_fill": 100,
            }
        )
        self.assertEqual(self.first("early")["fees"], 400)

    def test_report_cutoff_and_walk_forward(self):
        self.config["report_at"] = self.config["intents"][-1]["decision_at"]
        r = self.replay()
        self.assertEqual(r["metrics"]["spread"]["unresolved"], 1)
        self.assertIsNone(r["metrics"]["spread"]["net_pnl"])
        self.assertEqual(r["trials"]["spread"][-1]["issues"][0]["code"], "OPEN_POSITION")
        self.assertEqual(r["walk_forward"]["folds"][0]["training_ids"], ["week-1"])

    def test_late_fixing_never_trains_selection(self):
        self.market["fixings"][0]["ingested_at"] = self.config["intents"][2]["decision_at"]
        fold = self.replay()["walk_forward"]["folds"][0]
        self.assertIsNone(fold["training"]["spread"]["net_pnl"])
        self.assertEqual(fold["selected"], "early")
        self.config["strategies"] = self.config["strategies"][:1]
        self.assertIsNone(self.replay()["walk_forward"]["folds"][0]["selected"])

    def test_future_payoff_cannot_change_selection(self):
        first = self.replay()["walk_forward"]["folds"][0]
        self.market["fixings"][1]["spot"] = 3000000
        self.assertEqual(first, self.replay()["walk_forward"]["folds"][0])

    def test_explicit_id_and_strike_cannot_double_count_depth(self):
        self.config["intents"][0]["legs"][1] = {
            "underlying": "NIFTY-SYN",
            "right": "CE",
            "strike": 2300000,
            "side": "buy",
            "lots": 1,
        }
        self.assertFault("INVALID_INPUT", self.replay)

    def test_stress_is_excluded_from_walk_forward(self):
        r = self.replay()
        self.assertTrue(all("stress" not in f["training"] for f in r["walk_forward"]["folds"]))
        self.config["strategies"][-1]["walk_forward_candidate"] = True
        self.assertFault("INVALID_INPUT", self.replay)

    def test_held_out_totals_preserve_blocked_opportunities(self):
        r = self.replay()
        stats = r["walk_forward"]["out_of_sample"]
        self.assertEqual(
            (stats["net_pnl"], stats["scheduled"], stats["filled_lots"], stats["requested_lots"]),
            (-172810, 4, 4, 8),
        )

    def test_unaffordable_early_exit_preserves_obligation(self):
        self.market["quotes"][3]["ask"] = 500000
        t = self.first("early")
        self.assertEqual(len(t["fills"]), 3)
        self.assertEqual(t["issues"][-1]["code"], "INSUFFICIENT_MARGIN")
        self.assertEqual(t["settlements"][0]["version_id"], "W1-upper.v1")
