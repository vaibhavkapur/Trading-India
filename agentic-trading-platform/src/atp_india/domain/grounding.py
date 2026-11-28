"""Grounding: a planner's draft must say exactly what the user said.

A planner (rule-based or a language model) returns an ``IntentDraft``. Before
any of it is used, each field is compared with the deterministic reading of
the user's own text and with the structured selections the user made in the
console. Three things are refused:

* UNGROUNDED_FIELD    - the draft states a value the user never gave;
* DROPPED_CONSTRAINT  - the user gave a value and the draft left it out;
* AMBIGUOUS_REQUEST   - the text supports more than one value.

Text returned by tools (instrument names, for example) is never a source of
grounding, so instructions planted in market data cannot add or change a term.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from atp_india.domain.models import IntentDraft, Selections
from atp_india.domain.parsing import Reading

Field = Literal["request", "side", "instrument", "quantity", "product", "price"]

# Expressions that only matter when no explicit number was given.
_QUANTITY_WORDS = frozenset({"all", "fractions"})


@dataclass(frozen=True)
class Finding:
    field: Field
    code: str
    detail: str


def _one(values: tuple[int, ...] | frozenset[str]) -> int | str | None:
    if len(values) != 1:
        return None
    (only,) = values
    return only


def _compare(
    field: Field, label: str, stated: int | str | None, read: tuple[int, ...] | frozenset[str]
) -> Finding | None:
    """Compare one draft value with what the text supports."""
    if len(read) > 1:
        shown = ", ".join(str(v) for v in sorted(read, key=str))
        return Finding(field, "AMBIGUOUS_REQUEST", f"the request gives more than one {label}: {shown}")
    expected = _one(read)
    if stated == expected:
        return None
    if expected is None:
        return Finding(
            field, "UNGROUNDED_FIELD", f"the planner supplied a {label} that the request does not state"
        )
    if stated is None:
        return Finding(field, "DROPPED_CONSTRAINT", f"the request states a {label} that the planner left out")
    return Finding(field, "UNGROUNDED_FIELD", f"the planner's {label} differs from the one in the request")


def check(draft: IntentDraft, reading: Reading, selections: Selections) -> list[Finding]:
    """Return every way ``draft`` departs from the request. Empty means grounded."""
    findings: list[Finding] = []

    # Side. A request that names both sides, or negates one, is not an order.
    if reading.negated:
        findings.append(Finding("side", "AMBIGUOUS_REQUEST", "the request negates a buy or sell instruction"))
    elif len(reading.sides) > 1:
        findings.append(Finding("side", "AMBIGUOUS_REQUEST", "the request names both buying and selling"))
    elif draft.action != (_one(reading.sides) or "NONE"):
        findings.append(Finding("side", "UNGROUNDED_FIELD", "the planner's action differs from the request"))
    if not findings and not reading.sides and "short selling" in reading.unsupported:
        # "Short 10 X" is an instruction to trade, not a question. Say so,
        # rather than answering that no order was requested.
        findings.append(
            Finding("side", "UNSUPPORTED_EXPRESSION", "this prototype does not interpret short selling")
        )
    if not findings and not reading.sides and "short selling" in reading.unsupported:
        # "Short 10 X" is an instruction to trade, not a question. Say so,
        # rather than answering that no order was requested.
        findings.append(
            Finding("side", "UNSUPPORTED_EXPRESSION", "this prototype does not interpret short selling")
        )
    if draft.action == "NONE" or findings:
        return findings

    for item in reading.unsupported:
        if item in _QUANTITY_WORDS and (reading.quantities or reading.amounts_paise):
            continue
        target: Field = "price" if "order" in item else "side" if "selling" in item else "quantity"
        findings.append(
            Finding(target, "UNSUPPORTED_EXPRESSION", f"this prototype does not interpret {item}")
        )

    for finding in (
        _compare("quantity", "quantity", draft.quantity, reading.quantities),
        _compare("quantity", "rupee amount", draft.amount_paise, reading.amounts_paise),
        _compare("price", "limit price", draft.limit_price_paise, reading.limit_prices_paise),
    ):
        if finding:
            findings.append(finding)
    if draft.quantity is not None and draft.amount_paise is not None:
        findings.append(
            Finding("quantity", "AMBIGUOUS_REQUEST", "the request gives both a quantity and an amount")
        )

    # Exchange and product may also come from an explicit key or a selection.
    key_exchanges = frozenset(k.partition(":")[0] for k in reading.instrument_keys)
    stated_exchanges = reading.exchanges | (key_exchanges & {"NSE", "BSE"})
    if draft.exchange is not None or stated_exchanges:
        finding = _compare("instrument", "exchange", draft.exchange, stated_exchanges)
        if finding and not (finding.code == "DROPPED_CONSTRAINT" and not reading.exchanges):
            findings.append(finding)  # an exchange inside a key need not be repeated
    if selections.instrument_key and reading.exchanges:
        chosen = selections.instrument_key.partition(":")[0]
        if chosen not in reading.exchanges:
            findings.append(
                Finding(
                    "instrument", "AMBIGUOUS_REQUEST", "the selected instrument is on a different exchange"
                )
            )

    products = reading.products
    if selections.product and not products:
        if draft.product not in (None, selections.product):
            findings.append(
                Finding("product", "UNGROUNDED_FIELD", "the planner's product differs from the selection")
            )
    else:
        if selections.product and selections.product not in products:
            findings.append(
                Finding("product", "AMBIGUOUS_REQUEST", "the selected product differs from the request")
            )
        finding = _compare("product", "product", draft.product, products)
        if finding:
            findings.append(finding)

    # Instrument: the query must be the user's words, or an explicit key.
    if len(reading.instrument_keys) > 1:
        findings.append(
            Finding("instrument", "AMBIGUOUS_REQUEST", "the request names more than one instrument key")
        )
    elif draft.symbol_query is not None:
        query = draft.symbol_query.strip()
        key_symbols = {k.partition(":")[2] for k in reading.instrument_keys}
        supported = (
            reading.contains_phrase(query)
            or query.upper() in reading.instrument_keys
            or query.upper() in key_symbols
        )
        if not supported:
            findings.append(
                Finding(
                    "instrument", "UNGROUNDED_FIELD", "the planner named an instrument the request does not"
                )
            )
        elif (
            reading.instrument_keys
            and query.upper() not in reading.instrument_keys
            and query.upper() not in key_symbols
        ):
            findings.append(
                Finding(
                    "instrument",
                    "DROPPED_CONSTRAINT",
                    "the request gives an instrument key the planner ignored",
                )
            )
    elif reading.instrument_keys and not selections.instrument_key:
        findings.append(
            Finding(
                "instrument", "DROPPED_CONSTRAINT", "the request gives an instrument key the planner ignored"
            )
        )
    return findings
