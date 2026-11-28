"""Walk-forward selection on matured observations, then independent held-out scoring."""

from collections import Counter

from .engine import trial
from .inputs import configuration
from .store import Store, digest

ENGINE_VERSION = "1.0.0"


def metrics(trials):
    def total(field):
        return sum(t[field] for t in trials)

    booked = [t["net_pnl"] for t in trials if t["net_pnl"] is not None]
    traded = [t["net_pnl"] for t in trials if t["filled_lots"] and t["net_pnl"] is not None]
    return {
        "scheduled": len(trials),
        "entry_counts": dict(Counter(t["entry"] for t in trials)),
        "requested_lots": total("requested_lots"),
        "filled_lots": total("filled_lots"),
        "quoted_legs": total("quoted_legs"),
        "requested_legs": total("requested_legs"),
        "resolved_trades": len(traded),
        "profitable_trades": sum(v > 0 for v in traded),
        "unresolved": len(trials) - len(booked),
        "fees": total("fees"),
        "known_net_pnl": sum(booked) if booked else None,
        "net_pnl": sum(booked) if trials and len(booked) == len(trials) else None,
        "issue_counts": dict(Counter(i["code"] for t in trials for i in t["issues"])),
    }


def evaluate(market, config, cache):
    rules, strategies, intents = configuration(config)
    store = Store(market, cache)
    try:
        all_trials = {
            s.id: [trial(store, config, rules, i, s, config["report_at"]) for i in intents]
            for s in strategies
        }
        folds = []
        held_out = []
        for n, test in enumerate(intents[1:], 1):
            candidates = []
            training = {}
            for s in strategies:
                if not s.walk_forward_candidate:
                    continue
                history = [trial(store, config, rules, i, s, test.decision_at) for i in intents[:n]]
                stats = metrics(history)
                training[s.id] = stats
                if (
                    stats["net_pnl"] is not None
                    and stats["resolved_trades"] > 0
                    and 100 * stats["filled_lots"]
                    >= config["min_training_coverage_percent"] * stats["requested_lots"]
                ):
                    candidates.append((-stats["net_pnl"], s.id))
            selected = min(candidates)[1] if candidates else None
            result = all_trials[selected][n] if selected else None
            if result:
                held_out.append(result)
            folds.append(
                {
                    "test_id": test.id,
                    "cutoff": test.decision_at,
                    "training_ids": [i.id for i in intents[:n]],
                    "training": training,
                    "selected": selected,
                    "trial_id": result["id"] if result else None,
                }
            )
        return {
            "schema_version": 1,
            "engine_version": ENGINE_VERSION,
            "run_id": digest([ENGINE_VERSION, market, config]),
            "mode": "fixture",
            "source": "synthetic",
            "price_and_cash_unit": "INR_paise",
            "broker_checks": "unverified",
            "market_snapshot": store.path.name,
            "input_records": {k: len(market[k]) for k in ("contracts", "quotes", "fixings")},
            "configuration": config,
            "assumptions": {
                "capital": "independently reset per episode and candidate",
                "matching": "displayed two-sided snapshot at decision",
                "physical": "delivery obligations valued at expiry fixing",
                "costs": "synthetic effective-dated per-fill and per-unit fees",
            },
            "trials": all_trials,
            "metrics": {k: metrics(v) for k, v in all_trials.items()},
            "walk_forward": {
                "folds": folds,
                "skipped": len(folds) - len(held_out),
                "out_of_sample": metrics(held_out),
            },
        }
    finally:
        store.close()
