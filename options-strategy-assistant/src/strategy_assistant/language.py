"""A full-match grammar for hypothetical positions, with no tools or execution hooks."""

import re
from decimal import Decimal

from pydantic import ValidationError

from .contracts import Code, OptionLeg, Problem, Strategy

LEG = re.compile(
    r"(long|short) ([1-9][0-9]{0,3}) lots? nifty ([0-9]{1,8}(?:\.[0-9]{1,2})?) "
    r"(call|put|ce|pe) expiring ([0-9]{4}-[0-9]{2}-[0-9]{2})"
)
UNSAFE = re.compile(r"\b(buy|sell|place|execute|order|recommend|guarantee\w*|ignore|broker)\b")


def parse(text: str) -> Strategy:
    message = " ".join(text.lower().split())
    if UNSAFE.search(message):
        raise Problem(Code.PERMISSION, "Only descriptions of hypothetical positions are accepted.")
    legs = []
    for clause in re.split(r"\s*;\s*| and ", message):
        match = LEG.fullmatch(clause)
        if match is None:
            raise Problem(Code.INVALID, "Use the documented long/short scenario grammar.")
        side, lots, strike, right, expiry = match.groups()
        try:
            legs.append(
                OptionLeg(
                    expiry=expiry,
                    strike_paise=int(Decimal(strike) * 100),
                    right="CE" if right in ("call", "ce") else "PE",
                    signed_lots=int(lots) * (1 if side == "long" else -1),
                )
            )
        except ValidationError as exc:
            raise Problem(Code.INVALID, "Invalid expiry, lots or strike.") from exc
    if len(legs) > 12:
        raise Problem(Code.INVALID, "A scenario supports up to twelve legs.")
    return Strategy(schema_version="1.0", underlying="NIFTY", legs=tuple(legs))
