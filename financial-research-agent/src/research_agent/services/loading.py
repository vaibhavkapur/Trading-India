"""Shared helper for reading versioned JSON inputs with stable error codes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from ..domain.errors import ErrorCode, ResearchError

ModelT = TypeVar("ModelT", bound=BaseModel)


def read_json(path: Path, what: str) -> tuple[Any, bytes]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ResearchError(ErrorCode.SOURCE_UNAVAILABLE, f"{what} could not be read: {path.name}") from exc
    try:
        return json.loads(raw.decode("utf-8")), raw
    except (UnicodeDecodeError, ValueError) as exc:
        raise ResearchError(ErrorCode.INVALID_INPUT, f"{what} is not valid UTF-8 JSON: {path.name}") from exc


def check_schema_version(data: Any, what: str, supported: int = 1) -> None:
    if not isinstance(data, dict):
        raise ResearchError(ErrorCode.INVALID_INPUT, f"{what} must be a JSON object")
    version = data.get("schema_version")
    if type(version) is not int or version != supported:  # 1.0 and True are not the integer 1
        raise ResearchError(
            ErrorCode.UNSUPPORTED_SCHEMA_VERSION,
            f"{what} has schema_version {version!r}; this build supports {supported}",
        )


def validate(model: type[ModelT], data: Any, what: str) -> ModelT:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = [
            {"at": ".".join(str(p) for p in e["loc"]), "problem": e["msg"]} for e in exc.errors()[:10]
        ]
        raise ResearchError(
            ErrorCode.INVALID_INPUT, f"{what} failed validation", {"problems": problems}
        ) from exc


def load_model(model: type[ModelT], path: Path, what: str) -> tuple[ModelT, bytes]:
    data, raw = read_json(path, what)
    check_schema_version(data, what)
    return validate(model, data, what), raw
