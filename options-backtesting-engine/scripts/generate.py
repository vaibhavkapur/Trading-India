"""Generate an explicit, deterministic synthetic chain and strategy schedule."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def utc(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def generate():
    market = {
        "schema_version": 1,
        "source": "synthetic",
        "mode": "fixture",
        "capabilities": ["contract_versions", "top_of_book", "expiry_fixings"],
        "contracts": [],
        "quotes": [],
        "fixings": [],
    }
    start = datetime(2025, 2, 4, 4, 30, tzinfo=timezone.utc)
    strategies = [
        {
            "id": "spread",
            "walk_forward_candidate": True,
            "policy": "atomic",
            "exit": "expiry",
            "adverse_ticks": 0,
            "depth_percent": 100,
        },
        {
            "id": "early",
            "walk_forward_candidate": True,
            "policy": "atomic",
            "exit": "early",
            "adverse_ticks": 0,
            "depth_percent": 100,
        },
        {
            "id": "stress",
            "walk_forward_candidate": False,
            "policy": "partial",
            "exit": "expiry",
            "adverse_ticks": 2,
            "depth_percent": 50,
        },
    ]
    config = {
        "schema_version": 1,
        "capital": 2000000,
        "max_quote_age_seconds": 60,
        "report_at": utc(start + timedelta(weeks=5)),
        "settlement": {"index": "cash", "stock": "physical"},
        "rules": [
            {
                "effective_at": "2025-01-01T00:00:00Z",
                "per_fill": 50,
                "per_unit": 1,
                "short_margin_per_unit": 30000,
            }
        ],
        "min_training_coverage_percent": 50,
        "strategies": strategies,
        "intents": [],
    }
    for n, spot in enumerate((23150, 22900, 23075, 23200, 23025), 1):
        entry = start + timedelta(weeks=n - 1)
        exit_at = entry + timedelta(hours=2)
        expiry = entry + timedelta(days=2, hours=5, minutes=30)
        legs = []
        for label, strike, side, bid, ask in [
            ("lower", 23000, "buy", 9500, 10000),
            ("upper", 23100, "sell", 5500, 6000),
        ]:
            cid = f"W{n}-{label}"
            listed = entry - timedelta(days=2)
            if n == 4 and label == "upper":
                listed = entry + timedelta(seconds=1)
            c = {
                "id": cid + ".v1",
                "contract_id": cid,
                "underlying": "NIFTY-SYN",
                "segment": "index",
                "right": "CE",
                "strike": strike * 100,
                "lot": 25 if n < 3 else 30,
                "tick": 5,
                "effective_at": utc(listed),
                "expiry": utc(expiry),
                "observed_at": utc(listed),
                "ingested_at": utc(listed),
            }
            market["contracts"].append(c)
            for tag, when, move in [
                ("open", entry, 0),
                ("close", exit_at, 1000 if label == "lower" else 500),
            ]:
                if tag == "open" and n in (3, 4) and label == "upper":
                    continue
                seen = when - timedelta(seconds=3)
                market["quotes"].append(
                    {
                        "id": cid + "." + tag,
                        "version_id": c["id"],
                        "observed_at": utc(seen),
                        "ingested_at": utc(seen + timedelta(seconds=1)),
                        "bid": bid + move,
                        "ask": ask + move,
                        "bid_lots": 2 if n != 5 else 1,
                        "ask_lots": 2,
                    }
                )
            selector = (
                {"contract_id": cid}
                if n <= 2
                else {"underlying": c["underlying"], "right": c["right"], "strike": c["strike"]}
            )
            legs.append({**selector, "side": side, "lots": 1})
        fixed = utc(expiry + timedelta(minutes=5))
        market["fixings"].append(
            {
                "id": f"fix{n}",
                "underlying": "NIFTY-SYN",
                "expiry": utc(expiry),
                "observed_at": utc(expiry),
                "ingested_at": fixed,
                "spot": spot * 100,
            }
        )
        config["intents"].append(
            {
                "id": f"week-{n}",
                "decision_at": utc(entry),
                "exit_at": utc(exit_at),
                "expiry": utc(expiry),
                "legs": legs,
            }
        )
    return market, config


if __name__ == "__main__":
    market, config = generate()
    write(ROOT / "fixtures/market.v1.json", market)
    write(ROOT / "examples/spread.v1.json", config)
