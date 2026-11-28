"""Metric catalog: maps printed row labels to canonical metrics by exact normalised alias."""

from __future__ import annotations

import re
from pathlib import Path
from typing import List, Literal, Optional

from pydantic import Field

from ..domain.errors import ErrorCode, ResearchError
from ..domain.models import Contract
from .loading import load_model

_ENUMERATOR = re.compile(r"^(?:\(?(?:[ivxlc]{1,5}|[a-z]|\d{1,2})[.)]\s+)+", re.I)
_UNIT_HINT = re.compile(
    r"\((?:(?:in\s+)?(?:₹|rs\.?|inr|rupees?)\s*|face\s+value[^)]*|not\s+annuali[sz]ed)\)", re.I
)


_ROW_FORMULA = re.compile(r"\(\s*\d+(?:\s*[-+−]\s*\d+)+\s*\)")  # e.g. "Total income (1+2)"


def normalize_label(label: str) -> str:
    """Lowercase, drop list enumerators, unit hints and footnote marks, and collapse spacing."""
    text = label.replace("\u00a0", " ").strip().lower()
    text = _UNIT_HINT.sub(" ", text)
    text = _ROW_FORMULA.sub(" ", text)
    text = re.sub(r"[*#^†‡]+", " ", text)
    text = text.replace("&", " and ")
    text = _ENUMERATOR.sub("", text + " ").strip()
    text = re.sub(r"\s*/\s*", "/", text)
    text = re.sub(r"\s+", " ", text).strip(" :.-")
    return text


class MetricDefinition(Contract):
    metric: str = Field(pattern=r"^[a-z][a-z0-9_]{1,63}$")
    label: str
    unit_kind: Literal["money", "per_share"]
    aliases: List[str] = Field(min_length=1)


class CatalogModel(Contract):
    schema_version: Literal[1]
    catalog_version: str
    metrics: List[MetricDefinition] = Field(min_length=1)
    brief_defaults: List[str] = Field(min_length=1)
    growth_metrics: List[str] = Field(default_factory=list)


class MetricCatalog:
    def __init__(self, model: CatalogModel) -> None:
        self.model = model
        self.metrics = {m.metric: m for m in model.metrics}
        if len(self.metrics) != len(model.metrics):
            raise ResearchError(ErrorCode.INVALID_INPUT, "metric catalog repeats a metric key")
        self._aliases: dict[str, str] = {}
        for definition in model.metrics:
            for alias in definition.aliases:
                key = normalize_label(alias)
                if not key or self._aliases.get(key, definition.metric) != definition.metric:
                    raise ResearchError(
                        ErrorCode.INVALID_INPUT,
                        f"metric catalog alias {alias!r} is empty or maps to two metrics",
                    )
                self._aliases[key] = definition.metric
        for name in [*model.brief_defaults, *model.growth_metrics]:
            if name not in self.metrics:
                raise ResearchError(
                    ErrorCode.INVALID_INPUT, f"metric catalog refers to unknown metric {name!r}"
                )

    @classmethod
    def load(cls, path: Path) -> MetricCatalog:
        model, _ = load_model(CatalogModel, path, "metric catalog")
        return cls(model)

    @property
    def version(self) -> str:
        return self.model.catalog_version

    def match(self, label: str) -> Optional[MetricDefinition]:
        metric = self._aliases.get(normalize_label(label))
        return self.metrics[metric] if metric else None

    def require(self, metric: str) -> MetricDefinition:
        if metric not in self.metrics:
            raise ResearchError(
                ErrorCode.INVALID_INPUT, f"unknown metric {metric!r}", {"known": sorted(self.metrics)}
            )
        return self.metrics[metric]
