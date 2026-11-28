from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from factor_engine.config import CONFIG_VERSION, EngineConfig, PortfolioConfig, Settings
from factor_engine.errors import EngineError, ErrorCode


def _raw(**sections: Any) -> Dict[str, Any]:
    return {"config_version": CONFIG_VERSION, **sections}


def _code(raw: Dict[str, Any]) -> ErrorCode:
    with pytest.raises(EngineError) as excinfo:
        EngineConfig.from_mapping(raw)
    return excinfo.value.code


def test_baseline_file_loads_and_matches_code_defaults(baseline_config: EngineConfig) -> None:
    defaults = EngineConfig()
    for section in ("lags", "universe", "factors", "ranking", "portfolio", "walk_forward"):
        assert getattr(baseline_config, section) == getattr(defaults, section), section
    assert baseline_config.portfolio.name_cap_ppm == 80_000
    assert baseline_config.simulation.initial_capital_paise == 10_000_000_000
    assert len(baseline_config.variants) >= 5


def test_missing_or_wrong_version_is_rejected() -> None:
    assert _code({}) is ErrorCode.CONFIG_INVALID
    assert _code({"config_version": 2}) is ErrorCode.CONFIG_INVALID


@pytest.mark.parametrize(
    "raw",
    [
        _raw(portfolo={}),  # misspelt section
        _raw(portfolio={"top_k": 20}),  # unknown key
        _raw(portfolio={"name_cap": 0.08}),  # binary float where an exact decimal is required
        _raw(portfolio={"top_n": "20"}),  # string where an integer is required
        _raw(portfolio={"top_n": True}),
        _raw(portfolio={"weighting": "cap"}),
        _raw(portfolio={"buffer_rank": 5}),  # below top_n
        _raw(portfolio={"name_cap": "0.0000001"}),  # finer than a ppm
        _raw(portfolio={"turnover_cap": "0"}),
        _raw(lags={"decision_time_ist": "3pm"}),
        _raw(lags={"execution_lag_sessions": 0}),  # same-close execution would look ahead
        _raw(lags={"execution_lag_sessions": 11}),
        _raw(ranking={"winsor_lower_quantile": 0.6, "winsor_upper_quantile": 0.4}),
        _raw(ranking={"neutralization": "industry"}),
        _raw(ranking={"min_factors_present": 6}),
        _raw(factors={"group_weights": {"value": 1.0}}),  # must name every group
        _raw(factors={"momentum_skip_sessions": 300}),
        _raw(universe={"min_price_inr": "20.001"}),
        _raw(simulation={"initial_capital_inr": "0"}),
        _raw(simulation={"start_date": "2021-13-01"}),
        _raw(simulation={"start_date": "2022-01-01", "end_date": "2021-01-01"}),
        _raw(walk_forward={"selection_metric": "return"}),
        _raw(report={"demo_signal_date": "June 2021"}),
        _raw(
            sensitivity={"variants": [{"name": "baseline", "overrides": {"portfolio.top_n": 15}}]}
        ),
        _raw(sensitivity={"variants": [{"name": "x", "overrides": {}}]}),
        _raw(sensitivity={"variants": [{"name": "x", "overrides": {"portfolio.top_k": 1}}]}),
        _raw(sensitivity={"variants": [{"name": "x", "overrides": {"top_n": 1}}]}),
    ],
)
def test_invalid_configuration_is_rejected(raw: Dict[str, Any]) -> None:
    assert _code(raw) is ErrorCode.CONFIG_INVALID


def test_caps_that_cannot_be_fully_invested_are_infeasible() -> None:
    assert (
        _code(_raw(portfolio={"top_n": 10, "buffer_rank": 10})) is ErrorCode.INFEASIBLE_CONSTRAINTS
    )
    with pytest.raises(EngineError) as excinfo:
        PortfolioConfig(top_n=12, buffer_rank=12, name_cap="0.08").validate()
    assert excinfo.value.code is ErrorCode.INFEASIBLE_CONSTRAINTS
    PortfolioConfig(top_n=13, buffer_rank=13, name_cap="0.08").validate()  # 13 x 8% >= 100%


def test_a_bad_variant_fails_at_load_not_mid_run() -> None:
    raw = _raw(sensitivity={"variants": [{"name": "tiny", "overrides": {"portfolio.top_n": 5}}]})
    assert _code(raw) in (ErrorCode.CONFIG_INVALID, ErrorCode.INFEASIBLE_CONSTRAINTS)


def test_overrides_produce_a_validated_copy(baseline_config: EngineConfig) -> None:
    changed = baseline_config.with_overrides(
        {"portfolio.top_n": 30, "portfolio.buffer_rank": 45, "simulation.cost_multiplier": "2"}
    )
    assert changed.portfolio.top_n == 30
    assert str(changed.simulation.cost_multiplier_decimal) == "2"
    assert baseline_config.portfolio.top_n == 20  # the original is untouched
    assert changed.variants == ()
    assert changed.sha256() != baseline_config.sha256()


def test_config_hash_is_stable_across_loads(baseline_config: EngineConfig) -> None:
    again = EngineConfig.from_mapping(baseline_config.to_dict())
    assert again == baseline_config
    assert again.sha256() == baseline_config.sha256()


def test_missing_and_malformed_files(tmp_path: Path) -> None:
    with pytest.raises(EngineError) as excinfo:
        EngineConfig.from_file(tmp_path / "absent.toml")
    assert excinfo.value.code is ErrorCode.SOURCE_UNAVAILABLE
    broken = tmp_path / "broken.toml"
    broken.write_text("config_version = = 1\n", encoding="utf-8")
    with pytest.raises(EngineError) as excinfo:
        EngineConfig.from_file(broken)
    assert excinfo.value.code is ErrorCode.CONFIG_INVALID


def test_settings_default_to_fixture_mode() -> None:
    settings = Settings.from_env({})
    assert settings.trading_mode == "fixture"
    assert settings.fixtures_dir is None
    assert Settings.from_env({"FACTOR_ENGINE_LOG_LEVEL": "debug"}).log_level == "DEBUG"


@pytest.mark.parametrize("mode", ["paper", "sandbox", "live_read_only"])
def test_unimplemented_modes_fail_closed(mode: str) -> None:
    with pytest.raises(EngineError) as excinfo:
        Settings.from_env({"TRADING_MODE": mode})
    assert excinfo.value.code is ErrorCode.MISSING_CAPABILITY


@pytest.mark.parametrize("env", [{"TRADING_MODE": "live"}, {"FACTOR_ENGINE_LOG_LEVEL": "LOUD"}])
def test_unrecognised_settings_are_rejected(env: Dict[str, str]) -> None:
    with pytest.raises(EngineError) as excinfo:
        Settings.from_env(env)
    assert excinfo.value.code is ErrorCode.CONFIG_INVALID
