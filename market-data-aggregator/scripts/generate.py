"""Regenerate the checked-in fictional cash equity session using only Python's stdlib."""
import datetime as dt
import hashlib
import json
from pathlib import Path
import struct

DEST = Path(__file__).resolve().parents[1] / "fixtures" / "v1"
START = dt.datetime(2026, 11, 27, 3, 45, tzinfo=dt.timezone.utc)
SEC = int(START.timestamp())
PRODUCTS = {
    "zerodha": ("768001", "NSE", "full"),
    "groww": ("NSE:3000", "NSE", "ltp"),
    "upstox": ("NSE_EQ|SYNTH0000001", "NSE", "ltpc"),
    "dhan": ("BSE:8001", "BSE", "ticker"),
}


def write(name, data):
    (DEST / name).write_text(json.dumps(data, indent=2) + "\n")


def varint(n):
    out = bytearray()
    while n >= 128:
        out.append((n & 127) | 128)
        n >>= 7
    return bytes(out) + bytes([n])


def blob(field, value):
    return varint(field * 8 + 2) + varint(len(value)) + value


def generate():
    DEST.mkdir(exist_ok=True)
    kite = bytearray(184)
    struct.pack_into(">II", kite, 0, 768001, 12505)
    struct.pack_into(">I", kite, 44, SEC - 1)
    struct.pack_into(">I", kite, 60, SEC)
    struct.pack_into(">IIH", kite, 64, 10, 12500, 1)
    struct.pack_into(">IIH", kite, 124, 20, 12510, 2)
    (DEST / "kite.bin").write_bytes(struct.pack(">HH", 1, len(kite)) + kite)
    ticker = struct.pack("<BHBIfI", 2, 16, 4, 8001, 125.25, SEC - 5)
    (DEST / "dhan.bin").write_bytes(ticker)
    ltpc = b"\x09" + struct.pack("<d", 125.15) + b"\x10" + varint(SEC * 1000 - 100)
    feed = blob(1, b"NSE_EQ|SYNTH0000001") + blob(2, blob(1, ltpc))
    (DEST / "upstox.pb").write_bytes(b"\x08\x01" + blob(2, feed) + b"\x18" + varint(SEC * 1000))
    for name, price, offset in [("groww", 125.1, 0), ("groww-late", 124.5, -1000)]:
        write(name + ".json", {"ltp": {"NSE": {"CASH": {"3000": {
            "tsInMillis": float(SEC * 1000 + offset), "ltp": price}}}}})
    (DEST / "bad.bin").write_bytes(b"\x00\x01\x00\xb8\x00")
    mappings, handles, subs = [], {}, []
    steps = []

    def step(op, ms, source=None, generation=None, frame=None):
        row = dict(op=op, ms=ms)
        if source:
            row.update(source=source, generation=generation)
        if frame:
            row["frame"] = frame
        steps.append(row)

    for source, (key, exchange, product) in PRODUCTS.items():
        mappings.append(dict(source=source, key=key, instrument=exchange + ":CASH:SYNTH",
                             valid_from="2026-11-01", valid_until="2026-12-01"))
        handles["hnd_fixture_" + source] = dict(schema_version="bag.scoped_handle/v1", id="hnd_fixture_" + source,
                               broker=source, mode="fixture", consumer="market-data-aggregator",
                               scopes=["marketdata.read"], status="active",
                               created_at="2026-11-27T03:00:00Z", expires_at="2026-11-27T10:00:00Z")
        sub_id = hashlib.sha256("\0".join(("subscription/v1", source, key, product)).encode()).hexdigest()[:32]
        subs.append(dict(schema_version="mda.subscription/v1", id=sub_id, source=source, provider_key=key, product=product))
        step("connect", 0, source, 1)
    step("frame", 10, "zerodha", 1, "kite.bin")
    step("frame", 20, "groww", 1, "groww.json")
    step("frame", 30, "upstox", 1, "upstox.pb")
    step("drain", 30)
    step("disconnect", 40, "upstox", 1)
    step("connect", 50, "upstox", 2)
    step("connect", 50, "upstox", 2)
    step("frame", 60, "upstox", 2, "upstox.pb")
    step("frame", 65, "dhan", 1, "dhan.bin")
    step("drain", 65)
    step("frame", 70, "zerodha", 1, "bad.bin")
    step("frame", 80, "groww", 1, "groww-late.json")
    step("drain", 100)
    write("gateway.json", handles)
    write("registry.json", dict(schema_version="mda.instrument_map/v1", mappings=mappings))
    write("session.json", dict(schema_version="mda.replay/v1", mode="fixture", synthetic=True,
                               start=START.isoformat(), queue_capacity=2, fresh_ms=2000,
                               retention_ms=60000, subscription_quota=1, handle_ids={src: "hnd_fixture_" + src for src in PRODUCTS},
                               subscriptions=subs, steps=steps))


if __name__ == "__main__":
    generate()
