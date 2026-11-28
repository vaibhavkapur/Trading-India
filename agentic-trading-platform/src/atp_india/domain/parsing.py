"""Deterministic reading of a user's request.

This is not the planner. It is the yardstick the planner's output is measured
against: a quantity, amount, price, side, exchange or product is accepted only
when this module can find exactly that value in the user's own words. The
parser is deliberately narrow. Anything it cannot read with certainty (number
words, percentages, "all", lots, a bare decimal) is reported as unsupported
and becomes a clarifying question, never a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from atp_india.domain.money import MoneyError, rupees_to_paise

BUY_WORDS = frozenset(
    {"buy", "buying", "purchase", "purchasing", "acquire", "accumulate", "invest", "investing"}
)
SELL_WORDS = frozenset({"sell", "selling", "exit", "offload", "liquidate", "dispose"})
NEGATIONS = frozenset(
    {"not", "don't", "dont", "never", "no", "cannot", "can't", "cant", "won't", "wont", "avoid"}
)
EXCHANGES = frozenset({"NSE", "BSE"})
PRODUCT_WORDS = {"cnc": "CNC", "delivery": "CNC", "mis": "MIS", "intraday": "MIS"}
SHARE_UNITS = frozenset(
    {"share", "shares", "qty", "quantity", "unit", "units", "nos", "stock", "stocks", "scrips"}
)
MAGNITUDES = frozenset({"k", "thousand", "lakh", "lakhs", "lac", "lacs", "crore", "crores", "cr"})
PRICE_CUES = frozenset({"at", "@", "limit", "price", "rate"})
PRICE_FILLERS = frozenset({"a", "the", "of", "price", "limit", "rate", "is", "to"})
QUANTITY_CUES = frozenset({"qty", "quantity"})
UNSUPPORTED_WORDS = {
    "lot": "lots",
    "lots": "lots",
    "all": "all",
    "everything": "all",
    "entire": "all",
    "half": "fractions",
    "short": "short selling",
    "shorting": "short selling",
    "market": "market orders",
    "stoploss": "stop-loss orders",
    "sl": "stop-loss orders",
    "gtt": "GTT orders",
    "amo": "after-market orders",
}

STOPWORDS = (
    frozenset(
        """
    a an the of in on at for to and or with from by as if so but than then also only just more
    please pls kindly i me my mine we our you your it its is are be was do does did will would
    should could can may might let lets us this that these those there here now today tomorrow
    immediately asap quickly some any each per up upto max maximum min minimum about into onto
    want wants like need needs wish get give show tell check see know help make take place put
    order orders trade trades trading exchange product segment equity equities scrip company
    worth value amount investment spend spending using use money cash funds
    rupee rupees rs inr price priced rate quote quotes what whats what's how much many which
    who why when where yes ok okay hi hello hey thanks thank sir madam dear
    nse bse cnc mis delivery intraday limit share shares stock stocks qty quantity unit units nos
    """.split()
    )
    | BUY_WORDS
    | SELL_WORDS
    | NEGATIONS
    | MAGNITUDES
    | frozenset(UNSUPPORTED_WORDS)
)

MAX_CANDIDATES = 8
MAX_PHRASE_WORDS = 3

_TOKEN = re.compile(
    r"""
      (?P<key>[A-Za-z]{2,8}:[A-Za-z0-9][A-Za-z0-9&_-]*)
    | (?P<cur>₹|\brs\.?(?![a-z0-9]*[a-z])|\binr\b|\brupees?\b)
    | (?P<num>(?<![\w.])-?\d+(?:,\d+)*(?:\.\d+)?)(?P<suffix>%|k\b)?(?![A-Za-z0-9])
    | (?P<mixed>(?<![\w.])\d\w*)
    | (?P<word>[A-Za-z][A-Za-z0-9&'’-]*)
    | (?P<at>@)
    """,
    re.VERBOSE | re.IGNORECASE,
)
_NUMBER = re.compile(r"\d{1,3}(?:,\d{2,3})+(?:\.\d+)?|\d+(?:\.\d+)?")


@dataclass(frozen=True)
class _Token:
    kind: str  # key | cur | num | mixed | word | at
    text: str
    suffix: str = ""

    @property
    def lower(self) -> str:
        return self.text.lower().replace("’", "'")


@dataclass(frozen=True)
class Reading:
    """Everything the parser can state with certainty about a request."""

    sides: frozenset[str] = frozenset()
    negated: bool = False
    quantities: tuple[int, ...] = ()
    amounts_paise: tuple[int, ...] = ()
    limit_prices_paise: tuple[int, ...] = ()
    exchanges: frozenset[str] = frozenset()
    products: frozenset[str] = frozenset()
    instrument_keys: tuple[str, ...] = ()
    candidates: tuple[str, ...] = ()  # phrases that might name an instrument
    unsupported: tuple[str, ...] = ()  # things the parser will not interpret
    words: tuple[str, ...] = field(default=(), repr=False)  # lower-cased tokens, in order

    def contains_phrase(self, phrase: str) -> bool:
        """True when ``phrase`` appears in the request as a run of whole tokens."""
        wanted = tuple(t.lower for t in _tokens(phrase))
        if not wanted:
            return False
        n = len(wanted)
        return any(self.words[i : i + n] == wanted for i in range(len(self.words) - n + 1))


def _tokens(text: str) -> list[_Token]:
    out: list[_Token] = []
    for m in _TOKEN.finditer(text):
        kind = m.lastgroup if m.lastgroup != "suffix" else "num"
        if m.group("num") is not None:
            out.append(_Token("num", m.group("num"), (m.group("suffix") or "").lower()))
        elif kind is not None:
            out.append(_Token(kind, m.group(kind)))
    return out


def _unique(values: list[int]) -> tuple[int, ...]:
    return tuple(dict.fromkeys(values))


def parse(text: str) -> Reading:
    """Read ``text``. Pure and deterministic; never raises on user input."""
    tokens = _tokens(text)
    sides: set[str] = set()
    negated = False
    quantities: list[int] = []
    amounts: list[int] = []
    limits: list[int] = []
    exchanges: set[str] = set()
    products: set[str] = set()
    keys: list[str] = []
    unsupported: list[str] = []
    consumed: set[int] = set()  # token indexes that are not instrument-name material

    def word_at(i: int) -> str:
        return tokens[i].lower if 0 <= i < len(tokens) and tokens[i].kind in {"word", "at"} else ""

    for i, tok in enumerate(tokens):
        if tok.kind == "key":
            exchange, _, symbol = tok.text.upper().partition(":")
            keys.append(f"{exchange}:{symbol}")
            continue
        if tok.kind != "word":
            continue
        low = tok.lower
        if low in BUY_WORDS or low in SELL_WORDS:
            sides.add("BUY" if low in BUY_WORDS else "SELL")
            if any(word_at(j) in NEGATIONS for j in (i - 1, i - 2, i - 3)):
                negated = True
        if low.upper() in EXCHANGES:
            exchanges.add(low.upper())
        if low in PRODUCT_WORDS:
            products.add(PRODUCT_WORDS[low])
        if low in UNSUPPORTED_WORDS:
            unsupported.append(UNSUPPORTED_WORDS[low])

    for i, tok in enumerate(tokens):
        if tok.kind == "mixed":
            unsupported.append(f"the token {tok.text!r}")
        if tok.kind != "num":
            continue
        consumed.add(i)
        if tok.suffix == "%":
            unsupported.append("percentages")
            continue
        if tok.text.startswith("-") or not _NUMBER.fullmatch(tok.text):
            unsupported.append(f"the number {tok.text!r}")
            continue

        # What follows: an optional magnitude word, then an optional currency word.
        j = i + 1
        unit = "k" if tok.suffix == "k" else ""
        if not unit and word_at(j) in MAGNITUDES:
            unit = word_at(j)
            consumed.add(j)
            j += 1
        currency_after = j < len(tokens) and tokens[j].kind == "cur"
        if currency_after:
            j += 1
        currency_before = i > 0 and tokens[i - 1].kind == "cur"
        is_money = bool(unit) or currency_before or currency_after
        after = word_at(j)

        # What precedes: skip a currency marker and filler words to find a cue.
        b = i - 2 if currency_before else i - 1
        while b >= 0 and word_at(b) in PRICE_FILLERS and word_at(b) not in PRICE_CUES:
            b -= 1
        before = word_at(b)
        price_cue = before in PRICE_CUES

        is_decimal = "." in tok.text
        if after in SHARE_UNITS or (before in QUANTITY_CUES and not is_money):
            if is_money or is_decimal:
                unsupported.append(f"the quantity {tok.text!r}")
            else:
                quantities.append(int(tok.text.replace(",", "")))
            continue
        if after in {"lot", "lots"}:
            continue  # already reported through UNSUPPORTED_WORDS
        try:
            if price_cue:
                limits.append(rupees_to_paise(tok.text, unit))
            elif is_money:
                amounts.append(rupees_to_paise(tok.text, unit))
            elif is_decimal:
                unsupported.append(f"the number {tok.text!r}")
            else:
                quantities.append(int(tok.text.replace(",", "")))
        except MoneyError:
            unsupported.append(f"the amount {tok.text!r}")

    # Instrument-name candidates: runs of words that are not vocabulary.
    runs: list[list[str]] = []
    current: list[str] = []
    for i, tok in enumerate(tokens):
        usable = tok.kind == "word" and i not in consumed and tok.lower not in STOPWORDS and len(tok.text) > 1
        if usable:
            current.append(re.sub(r"['’]s$", "", tok.text))
        elif current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)

    phrases: list[str] = []
    for run in runs:
        if 1 < len(run) <= MAX_PHRASE_WORDS:
            phrases.append(" ".join(run))
        phrases.extend(run)
    # Ticker-like words first, so prose around a request cannot crowd the symbol out.
    ordered = sorted(
        dict.fromkeys(phrases), key=lambda p: 0 if (p.isupper() and " " not in p and len(p) >= 3) else 1
    )

    return Reading(
        sides=frozenset(sides),
        negated=negated,
        quantities=_unique(quantities),
        amounts_paise=_unique(amounts),
        limit_prices_paise=_unique(limits),
        exchanges=frozenset(exchanges),
        products=frozenset(products),
        instrument_keys=tuple(dict.fromkeys(keys)),
        candidates=tuple(ordered[:MAX_CANDIDATES]),
        unsupported=tuple(dict.fromkeys(unsupported)),
        words=tuple(t.lower for t in tokens),
    )
