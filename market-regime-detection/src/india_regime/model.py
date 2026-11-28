"""Small deterministic three-centroid model fitted on a preceding calendar window."""

from __future__ import annotations

import math
from dataclasses import asdict
from statistics import fmean, pstdev

from .contracts import STATES, ModelVersion, RegimeProbability, require, stable_id


def standardize(values, means, scales):
    return tuple((x - m) / s for x, m, s in zip(values, means, scales))


def squared_distance(a, b):
    return sum((x - y) ** 2 for x, y in zip(a, b))


def fit(history, config):
    require(len(history) == config.train_sessions, "wrong training window length")
    require(
        all(a.available_at < b.available_at for a, b in zip(history, history[1:])),
        "training rows must be in strictly increasing availability order",
    )
    valid = [row for row in history if row.values is not None]
    if len(valid) < math.ceil(config.train_sessions * 0.8):
        return None
    columns = tuple(zip(*(row.values for row in valid)))
    means = tuple(map(fmean, columns))
    scales = tuple(pstdev(col) or 1.0 for col in columns)
    points = [standardize(row.values, means, scales) for row in valid]
    # Start at actual training observations across the trailing-trend distribution.
    ordered = sorted(points, key=lambda p: (p[-1], p))
    centers = [ordered[(len(ordered) - 1) * q // 6] for q in (1, 3, 5)]
    for _ in range(60):
        groups = [[] for _ in centers]
        for point in points:
            distances = [squared_distance(point, center) for center in centers]
            groups[distances.index(min(distances))].append(point)
        if not all(groups):
            return None
        updated = [tuple(map(fmean, zip(*group))) for group in groups]
        if updated == centers:
            break
        centers = updated
    # Standardization preserves the ordering of the raw trailing log-return trend.
    centers = tuple(sorted(centers, key=lambda p: (p[-1], p)))
    if len({p[-1] for p in centers}) < 3:
        return None
    digest = stable_id("training", [f.id for f in history])
    model_id = stable_id(
        "model", ["rolling-kmeans.v1", asdict(config), digest, means, scales, centers]
    )
    return ModelVersion(
        model_id,
        history[0].available_at,
        history[-1].available_at,
        len(valid),
        means,
        scales,
        centers,
        digest,
    )


def predict(feature, model, config, unavailable_reason="training_warmup"):
    label, scores = "unknown", None
    reason = feature.status
    if feature.values is not None:
        if model is None:
            reason = unavailable_reason
        else:
            require(model.trained_through < feature.available_at, "training overlaps decision")
            point = standardize(feature.values, model.means, model.scales)
            distances = [squared_distance(point, c) for c in model.centers]
            nearest = min(distances)
            weights = [math.exp(-(d - nearest) / (2 * config.temperature)) for d in distances]
            total = sum(weights)
            scores = {s: w / total for s, w in zip(STATES, weights)}
            candidate = max(scores, key=scores.get)
            if scores[candidate] >= config.confidence_floor:
                label, reason = candidate, "classified"
            else:
                reason = "low_confidence"
    return RegimeProbability(
        feature.id, model.id if model else None, feature.available_at, label, reason, scores
    )
