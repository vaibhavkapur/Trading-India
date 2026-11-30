"""platform.canon/v1 — canonical JSON and content hashing.

Mirror of internal/canon/canon.go; both are tested against
contracts/canon-vectors.json. Numbers must be safe integers: fractions and
exponents are rejected because money travels as integer paise or decimal strings.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

SCHEME = "platform.canon/v1"
_MAX_SAFE = (1 << 53) - 1
_INT = re.compile(r"^-?(0|[1-9][0-9]*)$")


class CanonError(ValueError):
    """Raised when a value cannot be canonicalised."""


class _RawInt(int):
    pass


def _parse_int(text: str) -> int:
    if not _INT.match(text):
        raise CanonError(f"bad number {text!r}")
    value = int(text)
    if abs(value) > _MAX_SAFE:
        raise CanonError(f"integer {text} outside the safe range")
    return value


def _reject_float(text: str) -> Any:
    raise CanonError(f"non-integer number {text} (use integer paise or a decimal string)")


def _reject_constant(text: str) -> Any:
    raise CanonError(f"non-finite number {text}")


def _pairs(pairs: list) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise CanonError(f"duplicate key {key!r}")
        out[key] = value
    return out


def loads(doc: str | bytes) -> Any:
    """Parse JSON under canonical rules (no floats, no duplicate keys)."""
    if isinstance(doc, bytes):
        try:
            doc = doc.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CanonError("invalid UTF-8") from exc
    try:
        return json.loads(doc, parse_int=_parse_int, parse_float=_reject_float,
                          parse_constant=_reject_constant, object_pairs_hook=_pairs)
    except json.JSONDecodeError as exc:
        raise CanonError(str(exc)) from exc


_ESC = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _string(s: str) -> str:
    out = ['"']
    for ch in s:
        if ch in _ESC:
            out.append(_ESC[ch])
        elif ord(ch) < 0x20:
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _utf16_key(s: str) -> bytes:
    return s.encode("utf-16-be", "surrogatepass")


def _encode(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, int):
        if abs(value) > _MAX_SAFE:
            raise CanonError(f"integer {value} outside the safe range")
        return str(value)
    if isinstance(value, float):
        raise CanonError(f"non-integer number {value!r} (use integer paise or a decimal string)")
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_encode(v) for v in value) + "]"
    if isinstance(value, dict):
        for key in value:
            if not isinstance(key, str):
                raise CanonError(f"non-string key {key!r}")
        items = sorted(value.items(), key=lambda kv: _utf16_key(kv[0]))
        return "{" + ",".join(_string(k) + ":" + _encode(v) for k, v in items) + "}"
    raise CanonError(f"unsupported type {type(value).__name__}")


def dumps(value: Any) -> bytes:
    """Canonical bytes of a Python value."""
    return _encode(value).encode("utf-8")


def canonical_bytes(doc: str | bytes) -> bytes:
    """Canonical bytes of a JSON document."""
    return dumps(loads(doc))


def hash_bytes(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def hash_value(value: Any) -> str:
    """'sha256:<hex>' over the canonical form of a Python value."""
    return hash_bytes(dumps(value))
