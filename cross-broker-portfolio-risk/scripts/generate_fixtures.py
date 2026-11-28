"""Generate every synthetic input fixture from one definition.

Run with ``make fixtures``. The output is committed; a test regenerates it
in memory and fails if the committed files differ, so the fixtures cannot
drift from this definition.

Everything here is invented. The instruments (SYNBANK, SYN50, ...) do not
exist, the ISINs are placeholders that only match the ISIN shape, and the
prices, lot sizes, expiries and positions were chosen to make the arithmetic
easy to follow by hand. Broker names label which synthetic account a
snapshot belongs to; the snapshot format is this project's own normalised
contract, not any broker's API response.

Only the standard library is used so the generator does not depend on a
random stream that could change between NumPy versions.
"""

from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path
from statistics import NormalDist

FIXTURE_ROOT = Path(__file__).resolve().parents[1] / "fixtures"
_TS = "%Y-%m-%dT%H:%M:%SZ"

VALUATION_TIME = "2026-11-27T09:30:00Z"  # 15:00 IST
DEC_EXPIRY = "2026-12-29"
JAN_EXPIRY = "2027-01-28"

GATEWAY = "fixture:multi-broker-mcp-gateway"
MASTER = "fixture:instrument-master-service"
MARKET_DATA = "fixture:market-data-aggregator"
SECTORS = "fixture:sector-classification"

ISIN = {
    "SYNBANK": "INE0SYNBK011",
    "SYNENRG": "INE0SYNEN011",
    "SYNTECH": "INE0SYNTC011",
    "SYNPHAR": "INE0SYNPH011",
}

FUT_SYN50_DEC = f"NSE:FUT:SYN50:{DEC_EXPIRY}"
FUT_SYN50_JAN = f"NSE:FUT:SYN50:{JAN_EXPIRY}"
FUT_SYNBANK_DEC = f"NSE:FUT:SYNBANK:{DEC_EXPIRY}"
OPT_SYN50_CE = f"NSE:OPT:SYN50:{DEC_EXPIRY}:24500:CE"
OPT_SYN50_PE = f"NSE:OPT:SYN50:{DEC_EXPIRY}:23500:PE"


def equity(exchange: str, symbol: str) -> dict:
    return {
        "instrument_id": f"{exchange}:EQ:{symbol}",
        "exchange": exchange,
        "segment": f"{exchange}_EQ",
        "instrument_type": "EQUITY",
        "symbol": symbol,
        "lot_size": 1,
        "isin": ISIN[symbol],
        "series": "EQ" if exchange == "NSE" else "A",
        "tick_size": "0.05",
    }


def derivative(
    instrument_id: str,
    kind: str,
    symbol: str,
    underlying_id: str,
    expiry: str,
    lot: int,
    strike: str | None = None,
    right: str | None = None,
) -> dict:
    record = {
        "instrument_id": instrument_id,
        "exchange": "NSE",
        "segment": "NSE_FO",
        "instrument_type": kind,
        "symbol": symbol,
        "lot_size": lot,
        "underlying_id": underlying_id,
        "expiry": expiry,
        "tick_size": "0.05",
    }
    if strike is not None:
        record["strike"] = strike
        record["right"] = right
    return record


def instrument_master() -> dict:
    return {
        "schema_version": "cbpr.instrument_master.v1",
        "source": MASTER,
        "effective_date": "2026-11-27",
        "ingested_at": "2026-11-27T03:00:00Z",
        "instruments": [
            equity("NSE", "SYNBANK"),
            equity("BSE", "SYNBANK"),
            equity("NSE", "SYNENRG"),
            equity("NSE", "SYNTECH"),
            equity("NSE", "SYNPHAR"),
            {
                "instrument_id": "NSE:IDX:SYN50",
                "exchange": "NSE",
                "segment": "NSE_INDEX",
                "instrument_type": "INDEX",
                "symbol": "SYN50",
                "lot_size": 1,
            },
            derivative(FUT_SYN50_DEC, "FUTURE", "SYN50", "NSE:IDX:SYN50", DEC_EXPIRY, 50),
            derivative(FUT_SYN50_JAN, "FUTURE", "SYN50", "NSE:IDX:SYN50", JAN_EXPIRY, 50),
            derivative(FUT_SYNBANK_DEC, "FUTURE", "SYNBANK", "NSE:EQ:SYNBANK", DEC_EXPIRY, 400),
            derivative(
                OPT_SYN50_CE, "OPTION", "SYN50", "NSE:IDX:SYN50", DEC_EXPIRY, 50, "24500", "CE"
            ),
            derivative(
                OPT_SYN50_PE, "OPTION", "SYN50", "NSE:IDX:SYN50", DEC_EXPIRY, 50, "23500", "PE"
            ),
        ],
    }


def sector_map() -> dict:
    return {
        "schema_version": "cbpr.sector_map.v1",
        "source": SECTORS,
        "effective_date": "2026-11-27",
        "sectors": {
            f"EQ:{ISIN['SYNBANK']}": "FINANCIALS",
            f"EQ:{ISIN['SYNENRG']}": "ENERGY",
            f"EQ:{ISIN['SYNTECH']}": "IT",
            f"EQ:{ISIN['SYNPHAR']}": "PHARMA",
            "IDX:SYN50": "INDEX",
        },
    }


def quote(
    instrument_id: str,
    last: str,
    bid: str | None,
    ask: str | None,
    exchange_ts: str = "2026-11-27T09:29:55Z",
) -> dict:
    record = {"instrument_id": instrument_id, "last": last}
    if bid is not None and ask is not None:
        record["bid"] = bid
        record["ask"] = ask
    record["exchange_ts"] = exchange_ts
    # Local receive time trails the exchange stamp by one second.
    received = datetime.strptime(exchange_ts, _TS) + timedelta(seconds=1)
    record["receive_ts"] = received.strftime(_TS)
    record["source"] = MARKET_DATA
    return record


def quote_set(stale_energy: bool = False) -> dict:
    energy_ts = "2026-11-27T08:45:00Z" if stale_energy else "2026-11-27T09:29:55Z"
    return {
        "schema_version": "cbpr.quote_set.v1",
        "source": MARKET_DATA,
        "ingested_at": "2026-11-27T09:29:59Z",
        "quotes": [
            quote("NSE:EQ:SYNBANK", "1500.00", "1499.50", "1500.50"),
            quote("BSE:EQ:SYNBANK", "1499.00", "1498.00", "1500.00"),
            quote("NSE:EQ:SYNENRG", "2400.00", "2399.00", "2401.00", energy_ts),
            quote("NSE:EQ:SYNTECH", "3200.00", "3199.00", "3201.00"),
            # No two-sided market: valuation uncertainty is unknown, not zero.
            quote("NSE:EQ:SYNPHAR", "800.00", None, None),
            quote("NSE:IDX:SYN50", "24000.00", None, None),
            quote(FUT_SYN50_DEC, "24100.00", "24099.00", "24101.00"),
            quote(FUT_SYN50_JAN, "24220.00", "24218.00", "24222.00"),
            quote(FUT_SYNBANK_DEC, "1508.00", "1507.50", "1508.50"),
            quote(OPT_SYN50_CE, "210.00", "209.00", "211.00"),
            quote(OPT_SYN50_PE, "150.00", "149.00", "151.00"),
        ],
    }


def snapshot(
    broker: str, alias: str, as_of: str, ingested_at: str, holdings: list, positions: list
) -> dict:
    return {
        "schema_version": "cbpr.broker_snapshot.v1",
        "snapshot_id": f"{broker}-{alias}-20261127T0930Z",
        "broker": broker,
        "account_alias": alias,
        "mode": "fixture",
        "source": GATEWAY,
        "as_of": as_of,
        "ingested_at": ingested_at,
        "status": "OK",
        "scope": ["holdings", "positions"],
        "partial": False,
        "holdings": holdings,
        "positions": positions,
    }


def holding(instrument_id: str, free: int, pledged: int = 0) -> dict:
    return {"instrument_id": instrument_id, "free_quantity": free, "pledged_quantity": pledged}


def net_position(instrument_id: str, quantity: int, unit: str, lot: int | None = None) -> dict:
    record = {"instrument_id": instrument_id, "quantity": quantity, "quantity_unit": unit}
    if lot is not None:
        record["reported_lot_size"] = lot
    return record


def zerodha() -> dict:
    return snapshot(
        "zerodha",
        "zr-main",
        "2026-11-27T09:29:00Z",
        "2026-11-27T09:29:02Z",
        [holding("NSE:EQ:SYNBANK", 200, 100), holding("NSE:EQ:SYNENRG", 150)],
        # Quantities in units: 100 units of a 50-lot contract is 2 lots.
        [
            net_position(FUT_SYN50_DEC, 100, "UNITS", 50),
            net_position(OPT_SYN50_CE, -50, "UNITS", 50),
        ],
    )


def upstox() -> dict:
    return snapshot(
        "upstox",
        "ux-main",
        "2026-11-27T09:28:30Z",
        "2026-11-27T09:28:32Z",
        [holding("BSE:EQ:SYNBANK", 50), holding("NSE:EQ:SYNTECH", 80)],
        # The December future exactly offsets the Zerodha position; the
        # January future is a different contract and must not net with it.
        [
            net_position(FUT_SYN50_DEC, -100, "UNITS", 50),
            net_position(FUT_SYN50_JAN, 50, "UNITS", 50),
        ],
    )


def dhan() -> dict:
    return snapshot(
        "dhan",
        "dh-main",
        "2026-11-27T09:29:30Z",
        "2026-11-27T09:29:32Z",
        [holding("NSE:EQ:SYNPHAR", 300)],
        # Quantities in lots, to exercise the other unit convention.
        [net_position(OPT_SYN50_PE, 2, "LOTS"), net_position(FUT_SYNBANK_DEC, -1, "LOTS")],
    )


def dhan_unavailable() -> dict:
    return {
        "schema_version": "cbpr.broker_snapshot.v1",
        "snapshot_id": "dhan-dh-main-20261127T0930Z-unavailable",
        "broker": "dhan",
        "account_alias": "dh-main",
        "mode": "fixture",
        "source": GATEWAY,
        "as_of": "2026-11-27T09:29:30Z",
        "ingested_at": "2026-11-27T09:29:32Z",
        "status": "UNAVAILABLE",
        "error_code": "SOURCE_UNAVAILABLE",
        "scope": [],
        "partial": True,
        "holdings": [],
        "positions": [],
    }


def manifest(scenario_id: str, description: str, dhan_file: str, quotes_file: str) -> dict:
    return {
        "schema_version": "cbpr.scenario_manifest.v1",
        "scenario_id": scenario_id,
        "description": description,
        "mode": "fixture",
        "valuation_time": VALUATION_TIME,
        "accounts": [
            {
                "broker": "zerodha",
                "account_alias": "zr-main",
                "snapshot": "brokers/zerodha_zr-main.v1.json",
            },
            {
                "broker": "upstox",
                "account_alias": "ux-main",
                "snapshot": "brokers/upstox_ux-main.v1.json",
            },
            {"broker": "dhan", "account_alias": "dh-main", "snapshot": dhan_file},
        ],
        "instruments": "reference/instruments.v1.json",
        "quotes": quotes_file,
        "sectors": "reference/sectors.v1.json",
        "history": "market/closes_daily.csv",
    }


# --------------------------------------------------------------------------
# Price history
# --------------------------------------------------------------------------

HISTORY_SEED = 20261127
HISTORY_CLOSES = 261  # 260 daily returns, 10 more than the 250-day lookback
HISTORY_END = date(2026, 11, 26)
MARKET_DAILY_VOL = 0.009
# key: (beta to the market factor, idiosyncratic daily vol, final close)
HISTORY_SERIES = {
    f"EQ:{ISIN['SYNBANK']}": (1.1, 0.010, 1492.00),
    f"EQ:{ISIN['SYNENRG']}": (0.9, 0.011, 2410.00),
    f"EQ:{ISIN['SYNTECH']}": (1.0, 0.012, 3185.00),
    f"EQ:{ISIN['SYNPHAR']}": (0.7, 0.010, 805.00),
    "IDX:SYN50": (1.0, 0.001, 23950.00),
}


def weekdays_ending(end: date, count: int) -> list[date]:
    """The last ``count`` Monday-Friday dates up to ``end``. Exchange
    holidays are not modelled; this is a synthetic calendar."""
    days: list[date] = []
    current = end
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current -= timedelta(days=1)
    return list(reversed(days))


def price_history_csv() -> str:
    # Seeded on purpose: synthetic price paths must be reproducible, not secret.
    rng = random.Random(HISTORY_SEED)  # nosec B311
    normal = NormalDist()

    def draw() -> float:
        return normal.inv_cdf(min(max(rng.random(), 1e-12), 1 - 1e-12))

    days = weekdays_ending(HISTORY_END, HISTORY_CLOSES)
    paths = {key: [1.0] for key in HISTORY_SERIES}
    for _ in days[1:]:
        market = MARKET_DAILY_VOL * draw()
        for key, (beta, idio_vol, _final) in HISTORY_SERIES.items():
            daily_return = beta * market + idio_vol * draw()
            paths[key].append(paths[key][-1] * (1.0 + daily_return))

    lines = ["date,economic_key,close"]
    for index, day in enumerate(days):
        for key, (_beta, _idio, final) in HISTORY_SERIES.items():
            close = paths[key][index] * final / paths[key][-1]
            lines.append(f"{day.isoformat()},{key},{close:.2f}")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------


def _json(document: dict) -> str:
    return json.dumps(document, indent=2) + "\n"


def build_all() -> dict[str, str]:
    """Relative path -> file content for every generated fixture."""
    return {
        "reference/instruments.v1.json": _json(instrument_master()),
        "reference/sectors.v1.json": _json(sector_map()),
        "market/quotes_baseline.v1.json": _json(quote_set()),
        "market/quotes_stale_energy.v1.json": _json(quote_set(stale_energy=True)),
        "market/closes_daily.csv": price_history_csv(),
        "brokers/zerodha_zr-main.v1.json": _json(zerodha()),
        "brokers/upstox_ux-main.v1.json": _json(upstox()),
        "brokers/dhan_dh-main.v1.json": _json(dhan()),
        "brokers/dhan_dh-main.unavailable.v1.json": _json(dhan_unavailable()),
        "scenarios/baseline/manifest.json": _json(
            manifest(
                "baseline",
                "Three synthetic accounts, all sources available, all prices fresh.",
                "brokers/dhan_dh-main.v1.json",
                "market/quotes_baseline.v1.json",
            )
        ),
        "scenarios/degraded/manifest.json": _json(
            manifest(
                "degraded",
                "Same book, but the Dhan source is unavailable and the SYNENRG price is "
                "45 minutes old.",
                "brokers/dhan_dh-main.unavailable.v1.json",
                "market/quotes_stale_energy.v1.json",
            )
        ),
    }


def main() -> None:
    for relative, content in build_all().items():
        target = FIXTURE_ROOT / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        print(f"wrote fixtures/{relative}")


if __name__ == "__main__":
    main()
