import math
import unittest
from dataclasses import replace
from datetime import timedelta
from statistics import fmean, pstdev, stdev

from india_regime.adapter import ingest
from india_regime.contracts import RegimeError, session_close, stamp
from india_regime.engine import drift
from india_regime.evaluation import paper_strategy, state_metrics
from india_regime.features import threshold_state, trailing_features
from india_regime.model import fit, predict
from tests.common import sample, settings


class Calculations(unittest.TestCase):
    def test_feature_units_warmup_threshold(self):
        raw, _ = sample(sessions=6)
        panel = ingest(raw)
        rows = list(trailing_features(panel, settings()))
        self.assertTrue(all(f.status == "warmup" and f.values is None for f in rows[:-1]))
        closes = [b["index_close"] for b in raw["bars"]]
        returns = [math.log(b / a) for a, b in zip(closes, closes[1:])]
        self.assertEqual(rows[-1].values, (returns[-1], stdev(returns), 0, fmean(returns)))
        self.assertEqual(threshold_state(rows[-1], settings()), "bear")

    def test_freshness_boundaries(self):
        raw, _ = sample(sessions=9)
        session = ingest(raw).calendar[6]
        for lag, status in (
            (180, "ready"),
            (181, "stale_input"),
            (300, "stale_input"),
            (301, "source_unavailable"),
        ):
            raw["bars"][6]["ingested_at"] = stamp(session_close(session) + timedelta(seconds=lag))
            feature = list(trailing_features(ingest(raw), settings()))[6]
            self.assertEqual(feature.status, status)
            if lag > 300:
                self.assertIsNone(feature.observed_at)
                self.assertIsNone(feature.ingested_at)

    def test_scaler_alignment_and_degenerate_training(self):
        raw, _ = sample(sessions=114)
        cfg = settings()
        fs = list(trailing_features(ingest(raw), cfg))
        history = fs[5:101]
        model = fit(history, cfg)
        columns = tuple(zip(*(f.values for f in history)))
        self.assertEqual(model.means, tuple(map(fmean, columns)))
        self.assertEqual(model.scales, tuple(map(pstdev, columns)))
        self.assertEqual([p[-1] for p in model.centers], sorted(p[-1] for p in model.centers))
        with self.assertRaises(RegimeError):
            predict(history[-1], model, cfg)
        frozen = [replace(f, values=history[0].values) for f in history]
        self.assertIsNone(fit(frozen, cfg))
        empty = [replace(f, values=None, status="missing_breadth") for f in history]
        self.assertIsNone(fit(empty, cfg))

    def test_shift_units_and_absence_on_missing_input(self):
        raw, _ = sample(sessions=114)
        cfg = settings()
        fs = list(trailing_features(ingest(raw), cfg))
        model = fit(fs[5:101], cfg)
        shifted = tuple(
            m + 3 * s if i != 2 else m for i, (m, s) in enumerate(zip(model.means, model.scales))
        )
        window = [replace(f, values=shifted) for f in fs[-cfg.drift_window :]]
        event = drift(window, model, cfg)
        self.assertEqual(event.model_id, model.id)
        self.assertTrue(
            all(
                abs(z - (0 if name == "advancing_fraction" else 3)) < 1e-12
                for name, z in event.mean_shift_z.items()
            )
        )
        self.assertIsNone(drift(window[:-1], model, cfg))
        window[-1] = replace(window[-1], values=None, status="missing_breadth")
        self.assertIsNone(drift(window, model, cfg))

    def test_next_open_costs_marks_and_transition_counts(self):
        raw, _ = sample(sessions=4)
        raw["bars"][1].update(index_open=100, index_close=120)
        raw["bars"][3]["index_open"] = None
        p = ingest(raw)
        labels = ["bull", "range", "bull", "unknown"]
        result = paper_strategy(p.calendar, p.bars, [{"label": label} for label in labels], "label")
        self.assertEqual(
            (result["marked_sessions"], result["missing_marks"], result["exposed_sessions"]),
            (2, 1, 1),
        )
        returns = result["compounded_return_by_one_way_bps"]
        self.assertEqual(float(returns["0"]), 0.2)
        self.assertAlmostEqual(float(returns["10"]), 1.2 * 0.999 / 1.001 - 1)
        metrics = state_metrics(["bull", "bull", "unknown", "bull"])
        self.assertEqual(metrics["mean_run_sessions"]["bull"], 1.5)
        self.assertEqual(metrics["switch_rate"], 2 / 3)
