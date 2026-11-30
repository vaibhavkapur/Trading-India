import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "_lib"))
from adapter_testing import AdapterTestCase, lib  # noqa: E402

C = "broker-api-benchmark"
NS = {"ns": 1, "us": 1000, "ms": 10 ** 6, "s": 10 ** 9, "m": 60 * 10 ** 9, "h": 3600 * 10 ** 9}


def dur_ns(s: str) -> int:
    """Go duration string -> integer nanoseconds (independent of the component)."""
    total = 0
    for num, frac, unit in re.findall(r"(\d+)(?:\.(\d+))?(ns|us|ms|s|m|h)", s):
        total += int(num) * NS[unit] + (int(frac) * NS[unit] // 10 ** len(frac) if frac else 0)
    return total


def walk(node, path=""):
    if isinstance(node, dict):
        for k, v in node.items():
            yield from walk(v, path + "/" + k)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from walk(v, "%s[%d]" % (path, i))
    else:
        yield path, node


def inputs() -> pathlib.Path:
    return lib.run_dir(C) / "input"


def metric(broker: dict, group: str, key: str) -> dict:
    return broker[group][key]


class ContractTest(AdapterTestCase):
    component = C

    def test_contract_version_health_and_capabilities(self):
        self.assertEqual(self.ok("contract_version")["adapter_contract"], "adapter.broker-api-benchmark/v1")
        h = self.ok("health")
        self.assertEqual(h["status"], "ok")
        self.assertIn("baseline", h["native"]["benchmark_scenarios"])
        caps = self.ok("capabilities")
        self.assertEqual(caps["writes"], [])
        self.assertEqual(sorted(b["broker"] for b in caps["native"]["brokers"]), ["dhan", "groww", "upstox", "zerodha"])
        self.assertIn("quote_full", caps["native"]["brokers"][0]["operations"])

    def test_measure_is_a_job_result_with_integer_nanoseconds_only(self):
        r = self.ok("measure", {})
        self.assertEqual(sorted(r), ["limitations", "manifest", "research_only", "result"])
        self.assertIs(r["research_only"], True)
        m = r["manifest"]
        self.assertEqual((m["component"], m["native_schema"], m["temporal_splits"]), (C, "benchmark_report/v1", []))
        self.assertRegex(m["data_manifest_hash"], r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(m["result_hash"], lib.canon.hash_value(r["result"]))
        ns_values = [(p, v) for p, v in walk(r["result"]) if p.endswith("_ns")]
        self.assertGreater(len(ns_values), 400)
        for p, v in ns_values:
            self.assertTrue(v is None or (isinstance(v, int) and not isinstance(v, bool)), (p, v))
        for p, v in walk(r):
            self.assertNotIsInstance(v, float, p)
        b = r["result"]["brokers"][0]
        rtt = metric(b, "latency", "rest-full/rtt")
        for q in ("p50", "p95", "p99"):
            self.assertEqual(sorted(rtt[q]), ["caveat", "ci_high_ns", "ci_low_ns", "reliable", "value_ns"])
            self.assertIsInstance(rtt[q]["reliable"], bool)
        self.assertLessEqual(rtt["min_ns"], rtt["p50"]["value_ns"])
        self.assertLessEqual(rtt["p50"]["value_ns"], rtt["p95"]["value_ns"])
        self.assertLessEqual(rtt["p95"]["value_ns"], rtt["max_ns"])
        self.assertEqual(r["result"]["mode"], "fixture")
        self.assertEqual(r["result"]["transport"], "simulated")

    def test_limitations_say_it_is_a_scripted_mock_not_a_real_broker(self):
        r = self.ok("measure", {})
        text = " ".join(r["limitations"])
        self.assertIn("scripted mock broker endpoints", text)
        self.assertIn("not a measurement of any real broker", text)
        self.assertIn("FIXTURE_DATA", [c["code"] for c in r["result"]["caveats"]])
        self.assertIn("SIMULATED_TIME", [c["code"] for c in r["result"]["caveats"]])
        self.assertEqual(self.ok("broker_health", {})["limitations"], r["limitations"])

    def test_broker_health_shape(self):
        r = self.ok("broker_health", {})
        res = r["result"]
        self.assertEqual(res["source"], "fixture_benchmark")
        self.assertEqual(res["measured_at"], "2026-11-27T04:29:10.000000000Z")   # virtual start 03:45:00 + 50 s warmup + 43m20s window
        for b in res["brokers"]:
            self.assertEqual((b["source"], b["measured_at"]), ("fixture_benchmark", res["measured_at"]))
            self.assertIsInstance(b["sample_count"], int)
            for m in b["metrics"]:
                self.assertIn(m["state"], ("measured", "unknown"))
                self.assertEqual(m["state"] == "unknown", m["value_ns"] is None, m)
                self.assertEqual(m["state"] == "unknown", m["unknown_reason"] is not None, m)
            self.assertEqual(b["unknown_metrics"], [m["name"] for m in b["metrics"] if m["state"] == "unknown"])


class ScenarioTest(AdapterTestCase):
    component = C

    def test_run_config_is_projected_from_the_scenario(self):
        sc = self.scenario()
        proj = self.ok("project")
        cfg = json.loads((inputs() / "run-baseline.json").read_text())
        self.assertEqual(cfg["brokers"], sorted(sc.manifest["brokers"]))
        self.assertEqual(cfg["seed"], sc.manifest["seed"])
        self.assertEqual(cfg["fixture"]["start_at"], sc.clock_start)
        self.assertEqual((cfg["mode"], cfg["fixture"]["transport"]), ("fixture", "simulated"))
        im = json.loads((inputs() / "instrument-master.json").read_text())["instruments"]
        listing = next(l for l in sc.listings() if l["listing_id"] == "fixture:NSE:CASH:EQ:FIXCO")
        tok = {t["broker"]: t["token"] for t in listing["broker_tokens"]}
        self.assertEqual(len(im), 1)
        self.assertEqual((im[0]["symbol"], im[0]["exchange"], im[0]["tick_size_paise"]), ("FIXCO", "NSE", listing["tick_paise"]))
        self.assertEqual(im[0]["broker_keys"]["zerodha"]["exchange_tradingsymbol"], tok["zerodha"])
        self.assertEqual(im[0]["broker_keys"]["upstox"]["instrument_key"], tok["upstox"])
        self.assertEqual(im[0]["broker_keys"]["dhan"]["security_id"], tok["dhan"])
        self.assertEqual(proj["scenario_manifest_hash"], sc.manifest_hash)
        self.assertEqual(self.ok("project")["input_files"], proj["input_files"])
        for rel, sha in proj["input_files"].items():
            self.assertEqual(lib.file_sha256(lib.run_dir(C) / rel), sha)

    def test_measure_is_deterministic_and_covers_every_scenario_broker(self):
        sc = self.scenario()
        a, b = self.ok("measure", {"scenario": "baseline"}), self.ok("measure", {"scenario": "baseline"})
        self.assertEqual(a["manifest"]["result_hash"], b["manifest"]["result_hash"])
        self.assertEqual(a["result"], b["result"])
        res = a["result"]
        self.assertEqual([x["broker"] for x in res["brokers"]], sorted(sc.manifest["brokers"]))
        self.assertEqual(res["seed"], sc.manifest["seed"])
        self.assertEqual(a["manifest"]["seed"], sc.manifest["seed"])
        self.assertEqual(res["started_at"], sc.clock_start[:-1] + ".000000000Z")
        self.assertEqual(res["instrument"]["listing_id"], "fixture:NSE:CASH:EQ:FIXCO")
        proj = json.loads((lib.run_dir(C) / "projection.json").read_text())
        self.assertEqual(res["config_sha256"], proj["benchmark_scenarios"]["baseline"]["config_sha256"])
        self.assertEqual(a["manifest"]["config_sha256"], res["config_sha256"])
        self.assertIs(res["complete"], True)
        self.assertIs(res["inside_cash_session"], True)   # 09:15 IST

    def test_sample_counts_and_latencies_follow_the_projected_plan_and_script(self):
        cfg = json.loads((inputs() / "run-baseline.json").read_text())
        script = json.loads((inputs() / "scenarios" / "baseline.json").read_text())
        plan = next(p for p in cfg["plans"] if p["id"] == "rest-full")
        want_count = dur_ns(plan["window"]["duration"]) * plan["rate"]["max_requests"] // dur_ns(plan["rate"]["per"])
        self.assertEqual(want_count, 520)
        res = self.ok("measure", {})["result"]
        for b in res["brokers"]:
            lat = script["brokers"][b["broker"]]["rest"]["latency"]
            base, jitter = dur_ns(lat["base"]), dur_ns(lat["jitter"])
            rtt = metric(b, "latency", "rest-full/rtt")
            self.assertEqual(rtt["count"], want_count)
            self.assertGreaterEqual(rtt["min_ns"], base - jitter, b["broker"])
            self.assertLessEqual(abs(rtt["p50"]["value_ns"] - base), jitter, b["broker"])
            self.assertLessEqual(rtt["max_ns"], base + jitter + dur_ns(lat["tail_extra"]), b["broker"])
            self.assertTrue(rtt["p50"]["reliable"] and rtt["p95"]["reliable"] and rtt["p99"]["reliable"])
            rest = next(x for x in b["rest"] if x["plan"] == "rest-full")
            self.assertEqual(rest["coverage"]["measured"], want_count)
            self.assertEqual(rest["coverage_ratio"], "1")
            self.assertEqual(rest["error_count"], 0)
        # scripted bases are 30/40/50/60 ms in broker order: the adapter must not reorder or mix brokers
        p50 = [metric(b, "latency", "rest-full/rtt")["p50"]["value_ns"] for b in res["brokers"]]
        self.assertEqual(p50, sorted(p50))

    def test_delay_script_shifts_only_the_delayed_broker(self):
        base = {b["broker"]: b for b in self.ok("measure", {"scenario": "baseline"})["result"]["brokers"]}
        slow = {b["broker"]: b for b in self.ok("measure", {"scenario": "delay-100ms"})["result"]["brokers"]}
        script = json.loads((inputs() / "scenarios" / "delay-100ms.json").read_text())
        delay = dur_ns(script["brokers"]["groww"]["rest"]["faults"][0]["delay"])
        self.assertEqual(delay, 100 * 10 ** 6)
        diff = metric(slow["groww"], "latency", "rest-full/rtt")["min_ns"] - metric(base["groww"], "latency", "rest-full/rtt")["min_ns"]
        self.assertEqual(diff, delay)                       # min is exact (not a histogram bucket): same seed, +100 ms
        for other in ("dhan", "upstox", "zerodha"):
            self.assertEqual(metric(slow[other], "latency", "rest-full/rtt"), metric(base[other], "latency", "rest-full/rtt"))

    def test_low_sample_and_unreliable_metrics_are_unknown_in_health(self):
        base = self.ok("broker_health", {})["result"]
        self.assertEqual([b["broker"] for b in base["brokers"]], sorted(self.scenario().manifest["brokers"]))
        for b in base["brokers"]:
            by = {m["name"]: m for m in b["metrics"]}
            self.assertEqual(b["sample_count"], 520)
            self.assertEqual(by["latency_rtt_p50_ns"]["state"], "measured")
            # no outage in the baseline script: recovery was not measured -> unknown, never 0
            self.assertEqual((by["recovery_ws_recovery_p50_ns"]["state"], by["recovery_ws_recovery_p50_ns"]["value_ns"],
                              by["recovery_ws_recovery_p50_ns"]["unknown_reason"]), ("unknown", None, "not_measured"))
        rec = self.ok("broker_health", {"scenario": "ws-reconnect"})["result"]
        full = {b["broker"]: b for b in self.ok("measure", {"scenario": "ws-reconnect"})["result"]["brokers"]}
        for b in rec["brokers"]:
            by = {m["name"]: m for m in b["metrics"]}
            native = metric(full[b["broker"]], "latency", "rest-full/rtt")
            # 120 samples: the native p99 is reliable=false (insufficient_samples) -> unknown, although a number was observed
            self.assertIs(native["p99"]["reliable"], False)
            p99 = by["latency_rtt_p99_ns"]
            self.assertEqual((p99["state"], p99["value_ns"], p99["unknown_reason"], p99["reliable"]), ("unknown", None, "insufficient_samples", False))
            self.assertEqual(p99["observed_value_ns"], native["p99"]["value_ns"])
            self.assertEqual(by["latency_rtt_p50_ns"]["value_ns"], native["p50"]["value_ns"])
        dhan = {m["name"]: m for m in next(b for b in rec["brokers"] if b["broker"] == "dhan")["metrics"]}
        outages = next(s for s in full["dhan"]["streams"] if s["plan"] == "ws-ticks")["outages"]
        self.assertEqual(len(outages), 2)                   # two scripted drops -> 2 recovery samples: far too few
        self.assertEqual((dhan["recovery_ws_recovery_p50_ns"]["sample_count"], dhan["recovery_ws_recovery_p50_ns"]["state"],
                          dhan["recovery_ws_recovery_p50_ns"]["unknown_reason"]), (2, "unknown", "too_few_samples"))
        for o in outages:
            self.assertEqual(o["recovery_ns"], o["recovered_ns"] - o["detected_ns"])
        strict = self.ok("broker_health", {"min_samples": 1000})["result"]
        for b in strict["brokers"]:
            by = {m["name"]: m for m in b["metrics"]}
            self.assertEqual((by["latency_rtt_p50_ns"]["state"], by["latency_rtt_p50_ns"]["unknown_reason"]), ("unknown", "too_few_samples"))
            self.assertEqual(by["freshness_tick_age_p95_ns"]["state"], "measured")     # 5200 ticks

    def test_fault_script_halts_and_low_coverage_are_carried_not_hidden(self):
        r = self.ok("measure", {"scenario": "faults"})
        codes = {c["code"] for c in r["result"]["caveats"]}
        self.assertTrue({"BROKER_HALTED", "LOW_COVERAGE", "UNRELIABLE_QUANTILE"} <= codes, codes)
        groww = next(b for b in r["result"]["brokers"] if b["broker"] == "groww")
        rest = next(x for x in groww["rest"] if x["plan"] == "rest-full")
        self.assertIs(rest["halted"], True)                 # scripted expired credential after 5 minutes
        self.assertEqual(rest["auth_errors"], 3)            # auth_halt_after
        health = self.ok("broker_health", {"scenario": "faults"})["result"]
        self.assertIs(next(b for b in health["brokers"] if b["broker"] == "groww")["halted"], True)


class ErrorPathTest(AdapterTestCase):
    component = C

    def test_native_rejection_is_surfaced_with_its_code(self):
        e = self.err("measure", {"brokers": ["kite"]}, "INVALID_INPUT")
        self.assertEqual((e["native"]["native_code"], e["native"]["field"], e["native"]["exit_status"]), ("INVALID_INPUT", "brokers", 2))

    def test_invalid_requests(self):
        self.err("measure", {"scenario": "no-such-script"}, "NOT_FOUND")
        self.err("measure", {"scenario": 7}, "INVALID_INPUT")
        self.err("measure", {"brokers": []}, "INVALID_INPUT")
        self.err("broker_health", {"min_samples": 0}, "INVALID_INPUT")
        self.err("no_such_op", {}, "UNSUPPORTED")

    def test_live_and_loopback_paths_are_unreachable(self):
        self.err("measure", {}, "DENIED", env={"TRADING_MODE": "live_read_only"})
        for field in ("mode", "transport", "metrics_addr", "live"):
            self.err("measure", {field: "live_read_only"}, "INVALID_INPUT")
        # credentials in the caller's environment never reach the child and the run stays a simulated fixture run
        r = self.ok("measure", {}, env={"BROKERBENCH_LIVE_CONSENT": "yes", "BROKERBENCH_ZERODHA_API_KEY": "x", "TRADING_MODE": "paper"})
        self.assertEqual((r["result"]["mode"], r["result"]["transport"]), ("fixture", "simulated"))
        self.assertEqual({b["credential_source"] for b in r["result"]["brokers"]}, {"fixture"})
