"""The risk pipeline.

read-only snapshots -> identity/valuation -> exposure aggregation
    -> scenario risk -> limits/report
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from typing import Any, Optional

from cross_broker_risk.adapters import contracts as c
from cross_broker_risk.adapters.fixture_provider import RiskInputs
from cross_broker_risk.adapters.option_model import SharedBsmOptionModel
from cross_broker_risk.domain.consolidation import ConsolidationRules, consolidate
from cross_broker_risk.domain.exposure import aggregate_exposure
from cross_broker_risk.domain.historical import HistoricalRules, historical_risk
from cross_broker_risk.domain.limits import LimitSet, evaluate_limits
from cross_broker_risk.domain.models import (
    CoverageStatus,
    HistoricalRisk,
    HistoricalStatus,
    RiskExposure,
    StressResult,
    StressScenario,
    TradingMode,
)
from cross_broker_risk.domain.money import ZERO
from cross_broker_risk.domain.options import IST, OptionModel
from cross_broker_risk.domain.stress import run_scenario
from cross_broker_risk.domain.valuation import ValuationRules, value_positions
from cross_broker_risk.errors import ErrorCode, RiskEngineError
from cross_broker_risk.services.config import LoadedConfig, LoadedStressLibrary
from cross_broker_risk.services.observability import Metrics, log_event
from cross_broker_risk.services.report import build_report, build_warnings


class RiskEngine:
    def __init__(
        self,
        config: LoadedConfig,
        stress_library: LoadedStressLibrary,
        option_model: Optional[OptionModel] = None,
        metrics: Optional[Metrics] = None,
    ) -> None:
        self._config = config
        self._library = stress_library
        self._model: OptionModel = option_model or SharedBsmOptionModel()
        self.metrics = metrics or Metrics()

    @property
    def config(self) -> c.RiskConfigV1:
        return self._config.config

    @property
    def option_model_id(self) -> str:
        return str(getattr(self._model, "model_id", type(self._model).__name__))

    @property
    def scenarios(self) -> tuple[StressScenario, ...]:
        return self._library.scenarios

    def run(self, inputs: RiskInputs, correlation_id: Optional[str] = None) -> dict[str, Any]:
        correlation_id = correlation_id or uuid.uuid4().hex
        started = time.perf_counter()
        try:
            report = self._run(inputs)
        except RiskEngineError as exc:
            self.metrics.inc("risk_reports_total", outcome="failed")
            self.metrics.inc("risk_report_failures_total", code=exc.code.value)
            log_event(
                "risk_report_failed",
                correlation_id,
                scenario_id=inputs.scenario_id,
                code=exc.code.value,
            )
            raise
        duration = time.perf_counter() - started

        completeness = report["completeness"]
        outcome = completeness["status"].lower()
        self.metrics.inc("risk_reports_total", outcome=outcome)
        self.metrics.observe("risk_report_duration_seconds", duration)
        self.metrics.inc(
            "positions_total", report["exposure"]["valued_positions"], outcome="valued"
        )
        self.metrics.inc("positions_total", completeness["unvalued_positions"], outcome="unvalued")
        self.metrics.inc("positions_total", completeness["rejected_positions"], outcome="rejected")
        for warning in report["warnings"]:
            self.metrics.inc("report_warnings_total", code=warning["code"])
        self.metrics.gauge(
            "source_coverage_ratio",
            completeness["complete_accounts"] / completeness["expected_accounts"],
        )
        self.metrics.gauge(
            "stale_price_positions", float(report["freshness"]["stale_price_positions"])
        )
        log_event(
            "risk_report_generated",
            correlation_id,
            report_id=report["report_id"],
            scenario_id=inputs.scenario_id,
            completeness=completeness["status"],
            sources_expected=completeness["expected_accounts"],
            sources_complete=completeness["complete_accounts"],
            positions_valued=report["exposure"]["valued_positions"],
            positions_unvalued=completeness["unvalued_positions"],
            positions_rejected=completeness["rejected_positions"],
            warning_count=len(report["warnings"]),
            limit_breaches=len(report["limits"]["breaches"]),
            duration_ms=round(duration * 1000, 3),
        )
        return report

    def _run(self, inputs: RiskInputs) -> dict[str, Any]:
        if inputs.mode is not TradingMode.FIXTURE:
            raise RiskEngineError(
                ErrorCode.CAPABILITY_MISSING,
                f"mode '{inputs.mode.value}' is not implemented; only 'fixture' is available",
            )
        config = self.config
        valuation_rules = ValuationRules(
            quote_stale_after_seconds=config.valuation.quote_stale_after_seconds,
            risk_free_rate=config.valuation.risk_free_rate,
            expiry_time_ist=config.valuation.expiry_time_ist,
        )

        consolidation = consolidate(
            inputs.accounts,
            inputs.instruments,
            inputs.valuation_time,
            ConsolidationRules(inputs.mode, config.valuation.snapshot_stale_after_seconds),
        )
        valuations = value_positions(
            consolidation.positions,
            inputs.quotes,
            inputs.valuation_time,
            valuation_rules,
            self._model,
        )
        exposure = aggregate_exposure(valuations, inputs.sectors)
        stress = tuple(
            run_scenario(scenario, valuations, inputs.sectors, valuation_rules, self._model)
            for scenario in self._library.scenarios
        )
        self._reconcile(exposure, stress)

        data_complete = (
            all(cov.status is CoverageStatus.COMPLETE for cov in consolidation.coverage)
            and not consolidation.rejected
            and exposure.excluded_positions == 0
        )
        limit_checks = evaluate_limits(
            LimitSet(**config.limits.model_dump()), exposure, stress, data_complete
        )
        historical = self._historical(inputs, exposure, not data_complete)
        warnings = build_warnings(consolidation, valuations, exposure, historical)

        return build_report(
            inputs=inputs,
            config=config,
            config_sha256=self._config.sha256,
            stress_library_id=self._library.library_id,
            stress_library_sha256=self._library.sha256,
            option_model_id=self.option_model_id,
            consolidation=consolidation,
            valuations=valuations,
            exposure=exposure,
            stress=stress,
            limit_checks=limit_checks,
            historical=historical,
            warnings=warnings,
            data_complete=data_complete,
        )

    def _historical(
        self, inputs: RiskInputs, exposure: RiskExposure, partial: bool
    ) -> HistoricalRisk:
        settings = self.config.historical
        if not settings.enabled:
            return HistoricalRisk(
                status=HistoricalStatus.NOT_REQUESTED, detail="disabled in configuration"
            )
        net_delta = {u.key: u.delta_exposure.net for u in exposure.by_underlying}
        exposed = sorted(key for key, value in net_delta.items() if value != 0)
        valuation_date = inputs.valuation_time.astimezone(IST).date()
        table = (
            inputs.history.aligned_returns(exposed, valuation_date)
            if inputs.history is not None and exposed
            else None
        )
        return historical_risk(
            net_delta,
            table,
            valuation_date,
            HistoricalRules(
                lookback_observations=settings.lookback_observations,
                confidence_levels=tuple(settings.confidence_levels),
                max_history_age_days=settings.max_history_age_days,
                trading_days_per_year=settings.trading_days_per_year,
            ),
            partial,
        )

    def _reconcile(self, exposure: RiskExposure, stress: Sequence[StressResult]) -> None:
        """Cross-check aggregates against their components; fail closed.

        Every total is built from exact decimals, so any difference at all
        means a defect, and a report that does not add up must not be issued.
        """
        problems: list[str] = []
        if sum((g.notional.gross for g in exposure.contract_groups), ZERO) != (
            exposure.gross_notional
        ):
            problems.append("contract-group gross does not equal gross notional")
        if sum((b.net for b in exposure.by_account), ZERO) != exposure.net_notional:
            problems.append("per-account net does not equal net notional")
        if sum((u.delta_exposure.net for u in exposure.by_underlying), ZERO) != (
            exposure.net_delta_exposure
        ):
            problems.append("per-underlying delta does not equal net delta exposure")
        for result in stress:
            if sum(result.position_pnl.values(), ZERO) != result.total_pnl:
                problems.append(f"{result.scenario_id}: position P&L does not equal total")
        if problems:
            self.metrics.inc("reconciliation_failures_total", len(problems))
            raise RiskEngineError(
                ErrorCode.INTERNAL_INCONSISTENCY,
                "internal reconciliation failed: " + "; ".join(problems),
            )
