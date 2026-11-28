"""Bounded local-file adapter. Reports become visible only after a successful write."""

import json
import os
import tempfile
from pathlib import Path

from .contracts import LabError, require

MAX_INPUT_BYTES = 64 * 1024 * 1024


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate_json_key")
        result[key] = value
    return result


def load(path):
    try:
        if path.exists():
            require(path.is_file(), "input")
        with path.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        require(len(raw) <= MAX_INPUT_BYTES, "input_size")
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys)
    except (ValueError, RecursionError) as error:
        raise LabError("INVALID_INPUT", "json") from error
    except PermissionError as error:
        raise LabError("PERMISSION_DENIED", "input") from error
    except OSError as error:
        raise LabError("SOURCE_UNAVAILABLE", "input") from error


def write_report(path, content):
    temp = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=path.parent, mode="w", encoding="utf-8", delete=False
        ) as stream:
            temp = Path(stream.name)
            json.dump(content, stream, sort_keys=True, indent=2, allow_nan=False)
            stream.write("\n")
        os.replace(temp, path)
    except OSError as error:
        raise LabError("OUTPUT_UNAVAILABLE", "output") from error
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
