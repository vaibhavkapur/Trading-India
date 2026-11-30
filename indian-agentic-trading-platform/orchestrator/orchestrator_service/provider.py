"""Optional model provider behind a stable interface (ADR-009, ADR-012).

A provider turns the user's own words into a *suggested* order intent. It is never an authority:

  * It receives the user's text and nothing else: no holdings, balances, quotes, filings or tool output.
  * Its answer is untrusted text. `parse` accepts exactly one small JSON object with a closed set of fields, integer
    money and quantities, and enumerated values; anything else is rejected whole.
  * `ground` then requires every value in the answer to appear literally in the user's text, so a model cannot change a
    quantity or price, add an account, or do arithmetic.
  * What survives is rendered into one canonical sentence and handed to the same deterministic rule planner that
    handles typed text. The planner, the preview pipeline and the owner's approval decide everything after that.

If the provider is unavailable or its answer is rejected, the turn continues with the deterministic planner on the
user's original text (scenario E28).

The only provider in this build is `recorded`, which replays answers stored in a fixture file and makes no network
call. A network provider is deliberately absent: it would need explicit consent, redaction and an egress allowlist
entry, none of which exist here. `from_env` refuses any other name rather than ignore it.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re

PROMPT_TEMPLATE_VERSION = "order-intent/v1"
MAX_OUTPUT_CHARS = 2000
FIELDS = {"kind", "side", "symbol", "exchange", "quantity", "limit_paise", "broker"}
BROKERS = ("zerodha", "upstox", "groww", "dhan")
SYMBOL = re.compile(r"^[A-Z][A-Z0-9]{1,15}$")


class Unavailable(Exception):
    """The provider could not answer. Planning continues without it."""


class Malformed(Exception):
    """The provider answered, and the answer is not an acceptable order intent. It is discarded whole."""


class ModelProvider:
    """The stable interface. `suggest` returns the provider's raw text answer for one user message."""

    name = "none"
    version = "0"

    def suggest(self, text: str) -> str:
        raise Unavailable("no provider")


class RecordedProvider(ModelProvider):
    """Replays stored answers keyed by a hash of the normalised user text. Offline; for tests and demonstrations."""

    name = "recorded"

    def __init__(self, path: pathlib.Path):
        try:
            doc = json.loads(pathlib.Path(path).read_text("utf-8"))
        except (OSError, ValueError) as e:
            raise ValueError("recorded provider file is unreadable: %s" % e)
        self.version = str(doc.get("version", "unversioned"))
        self.records = {key(r["text"]): r for r in doc.get("records", [])}

    def suggest(self, text: str) -> str:
        r = self.records.get(key(text))
        if r is None or r.get("unavailable"):
            raise Unavailable("no recorded answer for this message")
        return r["output"]


def key(text: str) -> str:
    return hashlib.sha256(" ".join(text.lower().split()).encode("utf-8")).hexdigest()


def _no_float(s: str):
    raise Malformed("numbers must be integers (got %s)" % s)


def _no_duplicates(pairs: list) -> dict:
    out = {}
    for k, v in pairs:
        if k in out:
            raise Malformed("duplicate field %r" % k)
        out[k] = v
    return out


def parse(raw) -> dict:
    """Strictly parse a provider answer. Returns {"kind": "none"} or a complete order intent."""
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
        raise Malformed("answer is not a short text")
    try:
        doc = json.loads(raw, parse_float=_no_float, parse_constant=_no_float, object_pairs_hook=_no_duplicates)
    except ValueError as e:
        raise Malformed("answer is not one JSON object: %s" % e)
    if not isinstance(doc, dict):
        raise Malformed("answer is not a JSON object")
    extra = set(doc) - FIELDS
    if extra:
        raise Malformed("unknown field(s): %s" % ", ".join(sorted(extra)))
    if doc.get("kind") == "none":
        if set(doc) != {"kind"}:
            raise Malformed("a 'none' answer carries no other field")
        return {"kind": "none"}
    if doc.get("kind") != "order" or set(doc) != FIELDS:
        raise Malformed("an order answer needs exactly: %s" % ", ".join(sorted(FIELDS)))
    if doc["side"] not in ("BUY", "SELL") or doc["exchange"] not in ("NSE", "BSE") or doc["broker"] not in BROKERS:
        raise Malformed("side, exchange or broker is not an allowed value")
    if not isinstance(doc["symbol"], str) or not SYMBOL.match(doc["symbol"]):
        raise Malformed("symbol is not a plain ticker")
    for f in ("quantity", "limit_paise"):
        if type(doc[f]) is not int or not 0 < doc[f] < 10 ** 12:
            raise Malformed("%s must be a positive integer" % f)
    return doc


def ground(intent: dict, text: str) -> None:
    """Every value the provider states must be present in the user's own text. Raises Malformed otherwise."""
    lowered = text.lower()
    words = set(re.findall(r"[a-z0-9]+", lowered))
    numbers = set(re.findall(r"\d+(?:\.\d+)?", lowered))
    if intent["symbol"].lower() not in words:
        raise Malformed("the symbol is not in the request")
    if intent["broker"] not in words or intent["exchange"].lower() not in words:
        raise Malformed("the broker or exchange is not in the request")
    if intent["side"].lower() not in words and {"BUY": "buying", "SELL": "selling"}[intent["side"]] not in words:
        raise Malformed("the side is not in the request")
    if str(intent["quantity"]) not in numbers:
        raise Malformed("the quantity is not in the request")
    rupees, paise = divmod(intent["limit_paise"], 100)
    spellings = {"%d.%02d" % (rupees, paise)}
    if paise % 10 == 0:
        spellings.add("%d.%d" % (rupees, paise // 10))
    if paise == 0:
        spellings.add(str(rupees))
    if not spellings & numbers:
        raise Malformed("the limit price is not in the request")


def render(intent: dict) -> str:
    """The one sentence handed to the deterministic planner. Built from validated enumerations and integers only."""
    return "%s %d %s:%s at %d.%02d delivery in my %s account" % (
        intent["side"].lower(), intent["quantity"], intent["exchange"], intent["symbol"], intent["limit_paise"] // 100, intent["limit_paise"] % 100,
        intent["broker"])


def from_env(environ: dict, root: pathlib.Path):
    """None when no provider is configured. Raises ValueError for anything this build cannot honour."""
    name = (environ.get("IATP_LLM_PROVIDER") or "").strip()
    if not name:
        return None
    if name != "recorded":
        raise ValueError("model provider %r is not available: this build has only the deterministic planner and the offline `recorded` provider; "
                         "no network model is called" % name)
    path = pathlib.Path(environ.get("IATP_LLM_RECORDINGS") or (root / "fixtures" / "model" / "recorded-v1.json"))
    return RecordedProvider(path)
