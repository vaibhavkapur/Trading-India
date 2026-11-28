"""Reproducible evidence from the public service and example requests."""

import json
import platform
from pathlib import Path
from tempfile import NamedTemporaryFile

from plotly import graph_objects as go

from .contracts import Problem, ScenarioRequest
from .fixtures import ROOT, load_snapshot
from .pricing import european
from .service import analyze


def write_text_atomic(path: Path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
        tmp.write(content)
    Path(tmp.name).replace(path)


def example(name):
    return ScenarioRequest.model_validate_json((ROOT / "examples" / f"{name}.json").read_bytes())


def regression_evidence():
    # Classic S=K=100, r=5%, vol=20%, T=1 analytical reference.
    call = european(100, 100, 1, 0.05, 0.2, "CE")
    put = european(100, 100, 1, 0.05, 0.2, "PE")
    references = {"call_inr": 10.450583572185565, "put_inr": 5.573526022256971}
    actual = {"call_inr": call.price_inr, "put_inr": put.price_inr}
    return {
        "workload": "Two European vanilla options, spot and strike INR 100, one ACT/365F year, annual rate 5%, volatility 20%, zero yield",
        "seed": None,
        "environment": f"{platform.python_implementation()} {platform.python_version()} / {platform.system()} / {platform.machine()}",
        "baseline_inr": references,
        "computed_inr": actual,
        "max_absolute_error_inr": max(abs(actual[k] - v) for k, v in references.items()),
        "regression_tolerance_inr": 1e-12,
    }


def demo():
    snapshot = load_snapshot()
    spread = analyze(example("spread"), snapshot)
    long_call = analyze(example("long-call"), snapshot)
    try:
        analyze(example("unlisted"), snapshot)
    except Problem as exc:
        rejection = {"code": exc.code.value, "message": str(exc)}
    else:
        raise RuntimeError("Unlisted strike was accepted")
    return {
        "schema_version": "1.0",
        "mode": "fixture",
        "broker_checks": "unverified",
        "spread": spread.model_dump(mode="json"),
        "early_exit": analyze(example("early-exit"), snapshot).model_dump(mode="json"),
        "long_call": long_call.model_dump(mode="json"),
        "unlisted_strike": rejection,
        "assumptions": {
            "source": snapshot.model_dump(mode="json"),
            "pricing": "European Black-Scholes, zero dividend yield, ACT/365F",
            "fees": "One flat round-trip allowance per absolute lot",
            "margin": "Long premium plus haircut on gross short notional, rounded up to paise; no offsets",
        },
        "numerical_accuracy": regression_evidence(),
    }


def export(directory):
    data = demo()
    points = data["spread"]["payoff"]["points"]
    fig = go.Figure(
        go.Scatter(
            x=[p["spot_paise"] / 100 for p in points],
            y=[p["pnl_paise"] / 100 for p in points],
            mode="lines+markers",
        )
    )
    fig.update_layout(
        title="Synthetic NIFTY call spread at expiry",
        xaxis_title="Settlement index level",
        yaxis_title="Net profit / loss (INR)",
        template="plotly_white",
    )
    strikes = [leg["strike_paise"] / 100 for leg in data["spread"]["legs"]]
    padding = max(strikes) - min(strikes)
    fig.update_xaxes(
        range=[min(strikes) - padding, max(strikes) + padding], rangeslider_visible=True
    )
    html = fig.to_html(full_html=True, include_plotlyjs=True, div_id="expiry-payoff")
    write_text_atomic(directory / "payoff.html", html)
    write_text_atomic(
        directory / "validation.json", json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    )
