"""Rebuild the fixed, invented input universe; no account or network access."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def write_day(root, day, changed):
    folder = root / day
    folder.mkdir(parents=True, exist_ok=True)
    cash = [
        ("NSE", "LOTUSFIX", "IN0000000011", "41"),
        ("BSE", "LOTUSFIX", "IN0000000011", "42"),
        ("NSE", "CEDARNEW" if changed else "CEDARFIX", "IN0000000029", "43"),
        ("NSE", "NEWFIX" if changed else "OLDFIX", "IN0000000045" if changed else "IN0000000037", "77"),
    ]
    kite, groww, dhan, upstox = [], [], [], []
    for venue, symbol, isin, token in cash:
        tick = "0.01" if changed and token == "43" else "0.05"
        kite.append([token, symbol, symbol, "", "0", tick, 1, "EQ", venue, venue])
        groww.append([venue, "8"+token, symbol, "EQ", "CASH", "EQ", isin, "", "", "", 1, tick])
        dhan.append([venue, "E", "7"+token, "EQUITY", symbol, "EQ", isin, 1, tick])
        upstox.append(dict(exchange=venue, segment=venue+"_EQ", instrument_type="EQ",
                           trading_symbol=symbol, isin=isin, instrument_key=venue+"_EQ|"+isin,
                           tick_size=1 if tick=="0.01" else 5, lot_size=1))
    if not changed:
        for kind, token, strike in [("FUT", "91", ""), ("CE", "92", "100.00"), ("PE", "93", "100")]:
            symbol = "FIXINDEX26NOV"+kind
            kite.append([token, symbol, "FIXINDEX", "2026-11-24", strike, "0.05", 25,
                         kind, "NFO-FUT" if kind=="FUT" else "NFO-OPT", "NFO"])
            groww.append(["NSE", "8"+token, symbol, kind, "FNO", "", "", "FIXINDEX",
                          "2026-11-24", strike, 25, "0.050"])
    sources = []
    for broker, header, rows in [
        ("zerodha", "instrument_token tradingsymbol name expiry strike tick_size lot_size instrument_type segment exchange", kite),
        ("groww", "exchange exchange_token trading_symbol instrument_type segment series isin underlying_symbol expiry_date strike_price lot_size tick_size", groww),
        ("dhan", "EXCH_ID SEGMENT SECURITY_ID INSTRUMENT SYMBOL_NAME SERIES ISIN LOT_SIZE TICK_SIZE", dhan),
        ("upstox", "", upstox),
    ]:
        path = folder / (broker + (".csv" if header else ".json"))
        if header:
            with path.open("w", newline="") as stream:
                writer = csv.writer(stream, lineterminator="\n")
                writer.writerow(header.split())
                writer.writerows(rows)
        else:
            path.write_text(json.dumps(rows, indent=2)+"\n")
        sources.append(dict(broker=broker, source_version="fixture-"+day,
                            observed_at=day+"T03:00:00Z", file=path.name,
                            sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
    manifest = dict(schema_version=1, mode="fixture", effective_date=day, sources=sources)
    (folder/"manifest.json").write_text(json.dumps(manifest, indent=2)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=ROOT/"fixtures")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        dest = Path(temp) if args.check else args.out
        write_day(dest, "2026-11-20", False)
        write_day(dest, "2026-11-27", True)
        if args.check:
            def inventory(folder):
                return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}
            if inventory(dest) != inventory(args.out):
                raise SystemExit("Committed fixtures differ from the generator")
