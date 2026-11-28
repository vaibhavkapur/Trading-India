"""Strict fixture-only provider boundary and simulation configuration."""

import json
from pathlib import Path

from .domain import (
    ContractVersion,
    Fault,
    FeeRule,
    Fixing,
    HistoricalOptionQuote,
    MultiLegIntent,
    Strategy,
    record,
    require,
    stamp,
)


def read(path):
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "duplicate JSON key")
        return dict(pairs)

    try:
        data = json.loads(Path(path).read_bytes(), object_pairs_hook=unique)
    except OSError as exc:
        raise Fault("SOURCE_UNAVAILABLE", "input file unavailable") from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise Fault("INVALID_INPUT", "invalid JSON encoding") from exc
    check_version(data)
    return data


def check_version(data):
    require(type(data) is dict, "expected JSON object")
    require(
        type(data.get("schema_version")) is int and data["schema_version"] == 1,
        "unsupported schema",
        "MISSING_CAPABILITY",
    )


def rows(data, key, cls, unique_by="id", allow_empty=False):
    values = data.get(key)
    require(isinstance(values, list) and (allow_empty or values), f"invalid {key}")
    parsed = [record(cls, x) for x in values]
    require(len({getattr(x, unique_by) for x in parsed}) == len(parsed), f"duplicate {key} key")
    return parsed


def market(data):
    check_version(data)
    require(
        set(data)
        == {"schema_version", "source", "mode", "capabilities", "contracts", "quotes", "fixings"},
        "invalid market fields",
    )
    require(
        data.get("mode") == "fixture" and data.get("source") == "synthetic",
        "fixture source required",
        "PERMISSION_DENIED",
    )
    require(
        type(data.get("capabilities")) is list
        and {"contract_versions", "top_of_book", "expiry_fixings"}.issubset(
            x for x in data["capabilities"] if isinstance(x, str)
        ),
        "provider lacks required history",
        "MISSING_CAPABILITY",
    )
    contracts = rows(data, "contracts", ContractVersion)
    quotes = rows(data, "quotes", HistoricalOptionQuote, allow_empty=True)
    fixings = rows(data, "fixings", Fixing, allow_empty=True)
    versions = {c.id: c for c in contracts}
    identities = {}
    for c in contracts:
        identity = (c.underlying, c.segment, c.expiry, c.right, c.strike)
        require(
            identities.setdefault(c.contract_id, identity) == identity, "contract identity changed"
        )
    for q in quotes:
        c = versions.get(q.version_id)
        require(
            c is not None and c.effective_at <= q.observed_at < c.expiry,
            "quote outside version lifetime",
        )
        require(all(p is None or p % c.tick == 0 for p in (q.bid, q.ask)), "off-tick price")
    for series, keys in [
        (contracts, ("contract_id", "effective_at", "observed_at", "ingested_at")),
        (quotes, ("version_id", "observed_at", "ingested_at")),
        (fixings, ("underlying", "expiry", "observed_at", "ingested_at")),
    ]:
        require(
            len({tuple(getattr(row, k) for k in keys) for row in series}) == len(series),
            "ambiguous observation",
        )
    return contracts, quotes, fixings


def configuration(data):
    check_version(data)
    require(
        set(data)
        == {
            "schema_version",
            "capital",
            "max_quote_age_seconds",
            "report_at",
            "settlement",
            "rules",
            "strategies",
            "intents",
            "min_training_coverage_percent",
        },
        "invalid config fields",
    )
    stamp(data["report_at"])
    for key in ("capital", "max_quote_age_seconds", "min_training_coverage_percent"):
        require(type(data[key]) is int and data[key] >= 0, f"invalid {key}")
    require(
        data["capital"] > 0 and data["min_training_coverage_percent"] <= 100,
        "invalid simulation limits",
    )
    require(
        data["settlement"] == {"index": "cash", "stock": "physical"},
        "unsupported settlement mapping",
        "MISSING_CAPABILITY",
    )
    rules = sorted(rows(data, "rules", FeeRule, "effective_at"), key=lambda r: r.effective_at)
    strategies = rows(data, "strategies", Strategy)
    candidate_models = {
        (s.adverse_ticks, s.depth_percent) for s in strategies if s.walk_forward_candidate
    }
    require(
        len(candidate_models) == 1,
        "selection requires candidates with the same liquidity assumptions",
    )
    intents = sorted(rows(data, "intents", MultiLegIntent), key=lambda i: i.decision_at)
    require(rules[0].effective_at <= intents[0].decision_at, "missing effective fee rule")
    require(
        all(i.decision_at <= data["report_at"] for i in intents), "decision after report cutoff"
    )
    require(
        all(a.expiry < b.decision_at for a, b in zip(intents, intents[1:])),
        "walk-forward episodes overlap",
    )
    return rules, strategies, intents
