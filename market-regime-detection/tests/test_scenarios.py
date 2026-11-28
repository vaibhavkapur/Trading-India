import unittest
from copy import deepcopy
from statistics import fmean, pstdev

from india_regime.adapter import ingest
from india_regime.engine import replay
from tests.common import sample, settings


class WalkForward(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw, cls.truth = sample()
        cls.cfg = settings()
        cls.report = replay(ingest(cls.raw), cls.cfg, cls.truth)

    def test_future_mutation_and_truncation_across_refits(self):
        cutoff = 348
        prefix = {
            **self.raw,
            "calendar": self.raw["calendar"][:cutoff],
            "bars": self.raw["bars"][:cutoff],
        }
        changed = deepcopy(self.raw)
        for bar in changed["bars"][cutoff:]:
            bar.update(index_close=777, cash_closes={})
        for raw in (prefix, changed):
            report = replay(ingest(raw), self.cfg)
            for key in ("estimates", "features"):
                self.assertEqual(report[key][:cutoff], self.report[key][:cutoff])
            end = self.report["features"][cutoff - 1]["available_at"]
            self.assertEqual(
                [d for d in report["drift_events"] if d["available_at"] <= end],
                [d for d in self.report["drift_events"] if d["available_at"] <= end],
            )
        self.assertEqual(
            replay(ingest(self.raw), self.cfg, {k: "bull" for k in self.truth})["estimates"],
            self.report["estimates"],
        )

    def test_all_refits_use_only_prior_window(self):
        models = {m["id"]: m for m in self.report["models"]}
        self.assertEqual(len(models), 22)
        rows = self.report["features"]
        for i in range(
            self.cfg.lookback + self.cfg.train_sessions, len(rows), self.cfg.refit_every
        ):
            m = models[self.report["estimates"][i]["model_id"]]
            past = rows[i - self.cfg.train_sessions : i]
            self.assertEqual(
                (m["trained_from"], m["trained_through"]),
                (past[0]["available_at"], past[-1]["available_at"]),
            )
            self.assertLess(m["trained_through"], rows[i]["available_at"])
            cols = tuple(zip(*(r["values"] for r in past)))
            self.assertEqual(m["means"], tuple(map(fmean, cols)))
            self.assertEqual(m["scales"], tuple(map(pstdev, cols)))

    def test_normalization_and_immediate_low_confidence(self):
        unknown = 0
        for e in self.report["estimates"]:
            p = e["probabilities"]
            if p is None:
                self.assertEqual(e["label"], "unknown")
                continue
            self.assertAlmostEqual(sum(p.values()), 1, places=12)
            self.assertEqual(set(p), {"bull", "bear", "range"})
            if max(p.values()) < self.cfg.confidence_floor:
                unknown += 1
                self.assertEqual((e["label"], e["reason"]), ("unknown", "low_confidence"))
            else:
                self.assertEqual(e["label"], max(p, key=p.get))
        self.assertGreater(unknown, 0)

    def test_recovery_on_reference_and_alternate_seed(self):
        raw, truth = sample(seed=9131)
        for r in (self.report, replay(ingest(raw), self.cfg, truth)):
            recovery = r["evaluation"]["fixture_recovery"]["model"]
            self.assertGreaterEqual(recovery["accuracy_including_unknown"], 0.85)
            self.assertGreaterEqual(min(recovery["recall"].values()), 0.68)
        self.assertGreater(len(self.report["drift_events"]), 0)

    def test_partial_late_missing_abstain_and_recover(self):
        raw = deepcopy(self.raw)
        raw["bars"][120]["cash_closes"].pop(raw["members"][1])
        raw["bars"][130]["ingested_at"] = raw["bars"][133]["ingested_at"]
        del raw["bars"][140]
        r = replay(ingest(raw), self.cfg)
        for idx, reason in (
            (120, "missing_breadth"),
            (121, "missing_breadth"),
            (130, "source_unavailable"),
            (140, "source_unavailable"),
        ):
            self.assertEqual(r["estimates"][idx]["reason"], reason)
            self.assertIsNone(r["estimates"][idx]["probabilities"])
        self.assertIsNotNone(r["estimates"][122]["probabilities"])
        self.assertIsNone(r["features"][145]["values"])
        self.assertIsNotNone(r["features"][146]["values"])
        self.assertEqual(r["evaluation"]["paper"]["model"]["missing_marks"], 1)

    def test_degenerate_refits_retire_old_model(self):
        raw = deepcopy(self.raw)
        for bar in raw["bars"][115:220]:
            bar["cash_closes"] = {}
        r = replay(ingest(raw), self.cfg)
        self.assertGreater(r["diagnostics"]["failed_refits"], 0)
        self.assertEqual(r["estimates"][221]["reason"], "insufficient_training")
        self.assertIsNone(r["estimates"][221]["model_id"])
        self.assertIsNotNone(r["estimates"][-1]["model_id"])

    def test_version_and_report_links(self):
        models = {m["id"] for m in self.report["models"]}
        self.assertEqual(len(models), len(self.report["models"]))
        for row, feature in zip(self.report["estimates"], self.report["features"]):
            self.assertEqual(row["feature_id"], feature["id"])
            if row["model_id"]:
                self.assertIn(row["model_id"], models)
        for event in self.report["drift_events"]:
            self.assertIn(event["model_id"], models)
            self.assertGreaterEqual(
                max(map(abs, event["mean_shift_z"].values())), event["threshold"]
            )
