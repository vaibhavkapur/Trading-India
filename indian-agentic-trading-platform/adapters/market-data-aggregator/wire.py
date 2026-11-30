"""Broker wire-format encoders and the fixture bundle generator for market-data-aggregator.

The component only replays a compile-time embedded bundle (`fixtures/v1/*`), so the scenario quote
stream is projected into the four broker-native wire formats the component decodes:

  zerodha  Kite binary "full" packet (184 bytes, big endian): last price, exchange time, 5+5 depth levels
  dhan     16-byte little-endian ticker packet: float32 LTP rupees + last-trade time (seconds)
  upstox   protobuf FeedResponse with one LTPC entry: double LTP rupees + currentTs (ms)
  groww    JSON {"ltp": {EXCH: {"CASH": {token: {"ltp": rupees, "tsInMillis": ms}}}}}

Only the Kite format can carry a bid, an ask and their sizes. Everything that a format cannot carry is
counted in the returned `losses` so it can be reported instead of silently dropped.

Python 3.9, standard library only. Every price is checked to survive the float32/float64 round trip
exactly as the component will decode it; a price that would not is a hard error, never a rounding.
"""
from __future__ import annotations

import decimal
import hashlib
import json
import struct

SOURCES = ("zerodha", "groww", "upstox", "dhan")
PRODUCTS = {"zerodha": "full", "groww": "ltp", "upstox": "ltpc", "dhan": "ticker"}
OPEN_ENDED_UNTIL = "9999-12-31"      # the native registry needs an exclusive end date; the scenario's is open
QUEUE_CAPACITY = 64
RETENTION_MS = 86400000              # native maximum: nothing expires inside the 90 s session


class WireError(Exception):
    pass


def _rupees(paise: int) -> str:
    if isinstance(paise, bool) or not isinstance(paise, int) or paise <= 0:
        raise WireError("price must be a positive integer number of paise, got %r" % (paise,))
    return "%d.%02d" % (paise // 100, paise % 100)


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _blob(field: int, value: bytes) -> bytes:
    return _varint(field * 8 + 2) + _varint(len(value)) + value


def kite_full(token: int, last_paise: int, bid, ask, exchange_s: int) -> bytes:
    """One Kite 'full' packet. bid/ask are (price_paise, quantity) or None; a None side is an all-zero block."""
    p = bytearray(184)
    struct.pack_into(">Ii", p, 0, token, last_paise)
    struct.pack_into(">I", p, 60, exchange_s)          # exchange timestamp; offset 44 (last trade time) stays 0 = unknown
    if bid is not None:
        struct.pack_into(">ii", p, 64, bid[1], bid[0])  # first bid level: quantity, price
    if ask is not None:
        struct.pack_into(">ii", p, 124, ask[1], ask[0])  # first ask level
    return struct.pack(">HH", 1, 184) + bytes(p)


def dhan_ticker(exchange: str, security_id: int, last_paise: int, ltt_s: int) -> bytes:
    """Dhan ticker packet. The price is a float32; it must print back (shortest repr) as exactly the same paise."""
    packed = struct.pack("<f", int(last_paise) / 100)
    f32 = struct.unpack("<f", packed)[0]
    for digits in range(1, 10):
        text = "%.*e" % (digits - 1, f32)        # shortest digits that round-trip, as Go's FormatFloat(-1, 32)
        if struct.pack("<f", float(text)) == packed:
            break
    else:
        raise WireError("no shortest float32 text for %r" % last_paise)
    if decimal.Decimal(text) * 100 != last_paise:
        raise WireError("dhan float32 cannot carry %s rupees exactly (decodes as %s)" % (_rupees(last_paise), decimal.Decimal(text)))
    return struct.pack("<BHBI", 2, 16, {"NSE": 1, "BSE": 4}[exchange], security_id) + packed + struct.pack("<I", ltt_s)


def upstox_ltpc(key: str, last_paise: int, current_ts_ms: int) -> bytes:
    value = int(last_paise) / 100
    if decimal.Decimal(repr(value)) * 100 != last_paise:
        raise WireError("upstox double cannot carry %s rupees exactly" % _rupees(last_paise))
    ltpc = b"\x09" + struct.pack("<d", value)           # LTPC.ltp (fixed64); LTPC.ltt omitted = unknown
    entry = _blob(1, key.encode("utf-8")) + _blob(2, _blob(1, ltpc))
    return b"\x08\x01" + _blob(2, entry) + b"\x18" + _varint(current_ts_ms)


def groww_ltp(exchange: str, token: str, last_paise: int, ts_ms: int) -> bytes:
    # The price is written as a decimal literal, so no float is involved on this path.
    return ('{"ltp":{%s:{"CASH":{%s:{"tsInMillis":%d,"ltp":%s}}}}}'
            % (json.dumps(exchange), json.dumps(token), ts_ms, _rupees(last_paise))).encode("utf-8")


def native_instrument(listing: dict) -> str:
    return "%s:CASH:%s" % (listing["exchange"], listing["symbol"])


def provider_key(listing: dict, source: str, index: int):
    """(native provider key, scenario broker token). The native key is what the wire format can carry."""
    token = next(t for t in listing["broker_tokens"] if t["broker"] == source)
    if source == "zerodha":
        return str(701001 + index), token      # Kite tokens are uint32; scenario tokens are strings
    if source == "upstox":
        return token["token"], token
    if source == "dhan" and not token["token"].isdigit():
        raise WireError("dhan security id must be numeric, got %r" % token["token"])
    return "%s:%s" % (listing["exchange"], token["token"]), token


def _ms(lib, ts: str, start) -> int:
    delta = lib.parse_utc(ts) - start
    micros = delta.days * 86400 * 1000000 + delta.seconds * 1000000 + delta.microseconds
    if micros % 1000:
        raise WireError("timestamp %s is finer than a millisecond" % ts)
    return micros // 1000


def build_bundle(lib, scenario) -> dict:
    """Project the scenario into the component's embedded bundle. Returns {files: {name: bytes}, mapping, losses, ...}."""
    start = lib.parse_utc(scenario.clock_start)
    epoch_ms = int(start.timestamp()) * 1000
    listings = scenario.listings()
    by_listing = {l["listing_id"]: (i, l) for i, l in enumerate(listings)}
    policy = scenario.json("policy.json")
    fresh_ms = _find_key(policy, "max_quote_age_ms")
    if not isinstance(fresh_ms, int):
        raise WireError("policy.json has no integer max_quote_age_ms")

    keys, registry, subs = {}, [], []
    for i, l in enumerate(listings):
        for src in SOURCES:
            key, token = provider_key(l, src, i)
            keys[(src, l["listing_id"])] = key
            registry.append({"source": src, "key": key, "instrument": native_instrument(l),
                             "valid_from": token["valid_from"], "valid_until": OPEN_ENDED_UNTIL})
            sid = hashlib.sha256("\0".join(("subscription/v1", src, key, PRODUCTS[src])).encode()).hexdigest()[:32]
            subs.append({"schema_version": "mda.subscription/v1", "id": sid, "source": src, "provider_key": key, "product": PRODUCTS[src]})

    files, steps = {}, []
    generation = {s: 1 for s in SOURCES}
    seen_disconnect = set()
    losses = {s: {"quotes": 0, "bid_dropped": 0, "ask_dropped": 0, "bid_qty_dropped": 0, "ask_qty_dropped": 0} for s in SOURCES}
    events = scenario.jsonl("quotes.jsonl")
    workspaces = sorted({e["workspace_id"] for e in events})
    for i, e in enumerate(events):
        src, pl = e["source"]["broker"], e["payload"]
        ms = _ms(lib, e["received_at"], start)
        if e["event_type"] == "quote.gap":
            if pl.get("reason") != "disconnect":
                raise WireError("unsupported scenario gap reason %r" % pl.get("reason"))
            if (src, ms) not in seen_disconnect:
                seen_disconnect.add((src, ms))
                steps.append((ms, i, {"op": "disconnect", "ms": ms, "source": src, "generation": generation[src]}))
                generation[src] += 1
                back = ms + int(pl["expected_resume_after_ms"])
                steps.append((back, -1, {"op": "connect", "ms": back, "source": src, "generation": generation[src]}))
            continue
        if e["event_type"] != "quote.observed":
            raise WireError("unexpected scenario event type %r" % e["event_type"])
        idx, l = by_listing[pl["listing_id"]]
        key = keys[(src, l["listing_id"])]
        src_ms = _ms(lib, e["occurred_at"], start) + epoch_ms
        last = pl["last_paise"]
        loss = losses[src]
        loss["quotes"] += 1
        if src == "zerodha":
            if src_ms % 1000:
                raise WireError("Kite exchange time is whole seconds; %s is not" % e["occurred_at"])
            bid = None if pl["bid_paise"] is None else (pl["bid_paise"], pl["bid_qty"])
            ask = None if pl["ask_paise"] is None else (pl["ask_paise"], pl["ask_qty"])
            data, ext = kite_full(int(key), last, bid, ask, src_ms // 1000), "bin"
        else:
            for field in ("bid", "ask"):
                if pl[field + "_paise"] is not None:
                    loss[field + "_dropped"] += 1
                if pl[field + "_qty"] is not None:
                    loss[field + "_qty_dropped"] += 1
            if src == "dhan":
                if src_ms % 1000:
                    raise WireError("dhan trade time is whole seconds; %s is not" % e["occurred_at"])
                data, ext = dhan_ticker(l["exchange"], int(key.split(":")[1]), last, src_ms // 1000), "bin"
            elif src == "upstox":
                data, ext = upstox_ltpc(key, last, src_ms), "pb"
            else:
                data, ext = groww_ltp(l["exchange"], key.split(":", 1)[1], last, src_ms), "json"
        name = "f%05d-%s.%s" % (i, src, ext)
        files[name] = data
        steps.append((ms, i, {"op": "frame", "ms": ms, "source": src, "generation": generation[src], "frame": name}))
        steps.append((ms, i, {"op": "drain", "ms": ms}))
    steps.sort(key=lambda s: (s[0], s[1]))       # stable: frame then its drain; a reconnect sorts first at its instant

    close = scenario.manifest["virtual_clock"]["session_close"]
    handles = {"hnd_iatp_" + s: {"schema_version": "bag.scoped_handle/v1", "id": "hnd_iatp_" + s, "broker": s, "mode": "fixture",
                                 "consumer": "market-data-aggregator", "scopes": ["marketdata.read"], "status": "active",
                                 "created_at": scenario.manifest["market_date"] + "T00:00:00Z", "expires_at": close}
               for s in SOURCES}
    session = {"schema_version": "mda.replay/v1", "mode": "fixture", "synthetic": True, "start": scenario.clock_start,
               "queue_capacity": QUEUE_CAPACITY, "fresh_ms": fresh_ms, "retention_ms": RETENTION_MS,
               "subscription_quota": len(listings), "handle_ids": {s: "hnd_iatp_" + s for s in SOURCES}, "subscriptions": subs,
               "steps": [dict(op="connect", ms=0, source=s, generation=1) for s in SOURCES] + [s[2] for s in steps]}
    dump = lambda o: (json.dumps(o, indent=1, sort_keys=True) + "\n").encode("utf-8")  # noqa: E731
    files["session.json"] = dump(session)
    files["registry.json"] = dump({"schema_version": "mda.instrument_map/v1", "mappings": registry})
    files["gateway.json"] = dump(handles)
    return {
        "files": files,
        "fresh_ms": fresh_ms,
        "workspace_id": workspaces[0] if len(workspaces) == 1 else None,
        "instrument_to_listing": {native_instrument(l): l["listing_id"] for l in listings},
        "provider_keys": {s: {keys[(s, l["listing_id"])]: {"listing_id": l["listing_id"],
                                                           "scenario_token": next(t["token"] for t in l["broker_tokens"] if t["broker"] == s)}
                              for l in listings} for s in SOURCES},
        "losses": losses,
        "frames": {s: sum(1 for n in files if n.startswith("f") and ("-%s." % s) in n) for s in SOURCES},
    }


def _find_key(node, name):
    if isinstance(node, dict):
        if name in node:
            return node[name]
        for v in node.values():
            got = _find_key(v, name)
            if got is not None:
                return got
    elif isinstance(node, list):
        for v in node:
            got = _find_key(v, name)
            if got is not None:
                return got
    return None


def bundle_hashes(files: dict) -> dict:
    return {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}
