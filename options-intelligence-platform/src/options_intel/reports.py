import hashlib
import json
import os
import platform
import tempfile
from decimal import Decimal as D
from pathlib import Path

from .analytics import payoff
from .domain import ROOT, VERSION, day, read_json, require, version
from .pricing import estimate, price


def capabilities():
    data = read_json(ROOT / "fixtures/providers.json")
    version(data)
    day(data.get("reviewed_on"))
    require(
        data.get("runtime_provider") == "fixture-nse" and data.get("live_checks") == "unverified",
        "invalid fixture capability declaration",
    )
    providers = data.get("providers")
    require(isinstance(providers, list) and providers, "provider inventory missing")
    for entry in providers:
        require(
            isinstance(entry, dict)
            and all(
                isinstance(entry.get(k), str) and entry[k].strip()
                for k in ("name", "endpoint", "depth", "access")
            ),
            "invalid provider capability",
        )
        sources = entry.get("sources")
        require(
            isinstance(sources, list)
            and sources
            and all(isinstance(url, str) and url.startswith("https://") for url in sources),
            "invalid documentation references",
        )
    return data


def payoff_sample(row):
    strike = D(row["strike_inr"])
    # Include the kink, the breakeven and the tails of the local scenario.
    side = 1 if row["right"] == "C" else -1
    premium = D(row["mid_inr"])
    step = max(D("100"), (premium / 2).to_integral_value())
    grid = {max(D(0), strike + i * step) for i in range(-5, 6)}
    grid.add(max(D(0), strike + side * premium))
    return payoff(row, sorted(grid))


def numerical_evidence():
    args = (100, 100, 1, 0.05, 0)
    references = {"C": 10.450583572185565, "P": 5.573526022256971}
    comparisons = []
    for right, reference in references.items():
        fitted = price(*args, 0.2, right)
        iv = estimate(*args, reference, right).iv
        comparisons.append(
            {
                "right": right,
                "reference_premium": reference,
                "model_premium": fitted,
                "price_abs_error_inr": abs(fitted - reference),
                "recovered_iv": iv,
                "iv_abs_error": abs(iv - 0.2),
            }
        )
    return {
        "workload": "Two European ATM options, spot=strike=100, T=1 ACT/365F year, r=0.05, q=0, vol=0.20",
        "seed": None,
        "generation": "fixed inputs, no randomness",
        "environment": {
            "python": platform.python_version(),
            "platform": platform.system(),
            "machine": platform.machine(),
        },
        "regression_tolerances": {"price_abs_error_inr": 1e-10, "iv_abs_error": 1e-9},
        "comparisons": comparisons,
    }


def report(chain):
    return {
        "schema_version": VERSION,
        "chain": chain,
        "providers": capabilities(),
        "fixture_sha256": hashlib.sha256((ROOT / "fixtures/nifty.json").read_bytes()).hexdigest(),
        "assumptions": {
            "exercise": "European",
            "currency": "INR per underlying unit",
            "day_count": "ACT/365F",
            "forward": "S exp((r-q)T); continuous carry",
            "premium": "fresh two-sided midpoint",
            "oi_comparison": "same source, contract, unit and IST session with increasing fresh observations",
            "settlement": "synthetic expiry 15:30 IST",
            "lot_rule": "effective on listing date",
            "rates_and_lots": "synthetic",
            "broker_checks": "unverified",
        },
        "accuracy": numerical_evidence(),
        "payoff_examples": [
            payoff_sample(row) for row in chain["rows"] if row["model"]["status"] == "ok"
        ],
    }


def write_atomic(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp = Path(handle.name)
    try:
        with handle:
            handle.write(content)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def dashboard(chain):
    assets = ROOT / "web"
    payload = {
        "chain": chain,
        "payoffs": {
            r["contract_id"]: payoff_sample(r)
            for r in chain["rows"]
            if r["model"]["status"] == "ok"
        },
    }
    return (
        (assets / "index.html")
        .read_text(encoding="utf-8")
        .replace("/* APP_CSS */", (assets / "style.css").read_text(encoding="utf-8"))
        .replace("/* APP_JS */", (assets / "app.js").read_text(encoding="utf-8"))
        .replace("PAYLOAD_JSON", json.dumps(payload, allow_nan=False).replace("<", "\\u003c"))
    )
