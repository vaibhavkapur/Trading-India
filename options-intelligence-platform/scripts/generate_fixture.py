"""Generate the public synthetic replay, including deliberate quote faults."""

import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal as D

from options_intel.domain import IST, ROOT, VERSION, YEAR
from options_intel.pricing import price

NOW = datetime(2026, 11, 26, 11, 0, tzinfo=IST)


def generate():
    contracts = []
    for expiry, strikes in [
        ("2026-12-01", range(24200, 24900, 100)),
        ("2026-12-08", range(24400, 24700, 100)),
        ("2026-11-24", [24500]),
    ]:
        for k in strikes:
            for right in ("CE", "PE"):
                contracts.append(
                    {
                        "key": f"FX-{expiry}-{k}-{right}",
                        "expiry": expiry,
                        "strike": f"{k}.00",
                        "right": right,
                        "listed": "2026-10-12" if expiry != "2026-12-08" else "2026-11-02",
                    }
                )

    def snapshot(now, latest):
        rows = []
        spot = 24500 if latest else 24492
        for i, c in enumerate(contracts):
            k, expiry, right = int(D(c["strike"])), date.fromisoformat(c["expiry"]), c["right"][0]
            t = (datetime.combine(expiry, time(15, 30), IST) - now).total_seconds() / YEAR
            vol = (0.19 if expiry.day == 1 else 0.205) + abs(k - 24500) / 50000
            mid = D(str(price(spot, k, t, 0.06, 0.012, vol, right) if t > 0 else 25)).quantize(
                D("0.01")
            )
            age, oi = 2, 1500 + i * 17 + ((i % 5 - 2) * 25 if latest else 0)
            bid, ask = mid - D("0.10"), mid + D("0.10")
            if latest and expiry.day == 1:
                if (k, right) == (24200, "C"):
                    bid, ask = D("1.00"), D("1.20")
                if (k, right) == (24300, "P"):
                    age = 90
                if (k, right) == (24400, "P"):
                    bid = None
                if (k, right) == (24600, "C"):
                    bid, ask = bid + 5, ask + 5
                if (k, right) == (24700, "C"):
                    bid, ask = ask, bid
                if (k, right) == (24800, "P"):
                    oi = None
            rows.append(
                {
                    "key": c["key"],
                    "observed_at": (now - timedelta(seconds=age)).isoformat(),
                    "ingested_at": (now - timedelta(seconds=1)).isoformat(),
                    "bid_inr": str(bid) if bid is not None else None,
                    "ask_inr": str(ask),
                    "oi": oi,
                    "vendor": {"iv_pct": "19.15", "delta": "0.513"}
                    if k == 24500 and right == "C"
                    else {},
                }
            )
        return {
            "schema_version": VERSION,
            "as_of": now.isoformat(),
            "source": "fixture-nse",
            "spot_inr": f"{spot}.00",
            "spot_observed_at": now.isoformat(),
            "oi_unit": "contracts",
            "quotes": rows,
        }

    return {
        "schema_version": VERSION,
        "mode": "fixture",
        "universe": "NSE:NIFTY",
        "settings": {
            "rate": "0.0600",
            "dividend_yield": "0.0120",
            "max_age_seconds": 30,
            "parity_tolerance_inr": "0.05",
        },
        "lot_history": [
            {"from": "2026-10-01", "until": "2026-11-01", "lot": 50},
            {"from": "2026-11-01", "until": "2027-01-01", "lot": 65},
        ],
        "contracts": contracts,
        "previous": snapshot(NOW - timedelta(minutes=5), False),
        "current": snapshot(NOW, True),
    }


if __name__ == "__main__":
    (ROOT / "fixtures/nifty.json").write_text(
        json.dumps(generate(), indent=2) + "\n", encoding="utf-8"
    )
