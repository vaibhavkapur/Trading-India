"""Walk-forward research service and its versioned report boundary."""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from statistics import fmean

from .contracts import FEATURES, SOURCE, DriftEvent
from .evaluation import evaluate
from .features import threshold_state, trailing_features
from .model import fit, predict, standardize


def drift(window, model, config):
    if len(window) < config.drift_window or any(f.values is None for f in window):
        return None
    means = tuple(map(fmean, zip(*(f.values for f in window))))
    shifts = dict(zip(FEATURES, standardize(means, model.means, model.scales)))
    if max(map(abs, shifts.values())) < config.drift_threshold:
        return None
    return DriftEvent(
        model.id, window[-1].available_at, window[0].available_at, shifts, config.drift_threshold
    )


def replay(panel, config, truth=None):
    features, estimates, models, events = [], [], [], []
    model = None
    first = config.lookback + config.train_sessions
    failures = 0
    for i, feature in enumerate(trailing_features(panel, config)):
        if i >= first and (i - first) % config.refit_every == 0:
            model = fit(features[-config.train_sessions :], config)
            if model:
                models.append(asdict(model))
            else:
                failures += 1
        decision = predict(
            feature, model, config, "insufficient_training" if i >= first else "training_warmup"
        )
        estimates.append(
            {
                **asdict(decision),
                "id": decision.id,
                "session": feature.session,
                "baseline": threshold_state(feature, config),
            }
        )
        features.append(feature)
        if model:
            event = drift(features[-config.drift_window :], model, config)
            if event:
                events.append({**asdict(event), "id": event.id})
    serialized_features = [{**asdict(f), "id": f.id} for f in features]
    lags = [(bar.ingested_at - bar.observed_at).total_seconds() for bar in panel.bars.values()]
    conf_sessions = [e for e in estimates if e["probabilities"] is not None]
    return {
        "schema_version": "regime-report.v1",
        "source": SOURCE,
        "mode": "fixture",
        "config": asdict(config),
        "feature_order": FEATURES,
        "models": models,
        "features": serialized_features,
        "estimates": estimates,
        "drift_events": events,
        "evaluation": evaluate(panel, estimates, first, truth),
        "diagnostics": {
            "scheduled_sessions": len(features),
            "received_bars": len(panel.bars),
            "feature_status_counts": dict(Counter(f.status for f in features)),
            "decision_reason_counts": dict(Counter(e["reason"] for e in estimates)),
            "ready_fraction": sum(f.values is not None for f in features) / len(features),
            "max_receive_lag_seconds": max(lags, default=None),
            "failed_refits": failures,
            "max_probability_sum_error": max(
                (abs(sum(e["probabilities"].values()) - 1) for e in conf_sessions), default=None
            ),
        },
    }
