from options_intel.domain import ROOT, read_json


def fixture():
    return read_json(ROOT / "fixtures/nifty.json")


def row(chain, strike=24500, right="C", expiry="2026-12-01"):
    return next(
        r
        for r in chain["rows"]
        if r["contract_id"] == f"OPT:NIFTY:{expiry.replace('-', '')}:{right}:{strike:.4f}"
    )
