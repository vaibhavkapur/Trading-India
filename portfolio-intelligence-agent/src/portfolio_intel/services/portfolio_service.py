"""PortfolioIntelligenceService: end-to-end read-only portfolio intelligence orchestrator."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from portfolio_intel.adapters.live_guard import BROKER_CAPABILITY_MATRIX, ReadOnlyTransportGuard
from portfolio_intel.adapters.protocols import PortfolioDataAdapter, ScenarioBundle
from portfolio_intel.config import Settings
from portfolio_intel.domain.analytics import (
    QuoteDirectory,
    apply_scenario_shock,
    compute_exposure_breakdown,
)
from portfolio_intel.domain.consolidation import InstrumentDirectory, consolidate_holdings
from portfolio_intel.domain.explanation import ExplanationProvider, generate_verified_explanation
from portfolio_intel.domain.models import (
    PortfolioReport,
    ScenarioResult,
    ScenarioShock,
    TradingMode,
    format_ist,
)
from portfolio_intel.errors import ErrorCode, PortfolioIntelError
from portfolio_intel.observability import MetricsRegistry, StructuredLogger, new_correlation_id


class PortfolioIntelligenceService:
    """Coordinates read-only ingestion, ISIN consolidation, analytics, and explanations."""

    def __init__(
        self,
        *,
        settings: Settings,
        adapter: PortfolioDataAdapter,
        explanation_provider: ExplanationProvider | None = None,
        logger: StructuredLogger | None = None,
        metrics: MetricsRegistry | None = None,
    ) -> None:
        self.settings = settings
        self.adapter = adapter
        self.explanation_provider = explanation_provider
        self.logger = logger or StructuredLogger()
        self.metrics = metrics or MetricsRegistry()
        self.guard = ReadOnlyTransportGuard(settings=settings)

    def list_scenarios(self) -> tuple[str, ...]:
        return self.adapter.list_scenarios()

    def execute_read_only_tool(
        self, operation: str, *, scenario: str | None = None
    ) -> dict[str, Any]:
        """Read-only tool dispatcher proving write operations fail closed."""
        self.guard.assert_operation_allowed(operation)
        target = scenario or self.settings.default_scenario
        if operation in ("analyze_portfolio", "explain_portfolio"):
            report = self.generate_report(scenario=target)
            return report.model_dump(mode="json")
        bundle = self.adapter.load_scenario(target)
        return {
            "operation": operation,
            "scenario": target,
            "available_accounts": sum(1 for s in bundle.snapshots if s.available),
            "expected_accounts": len(bundle.snapshots),
        }

    def generate_report(
        self,
        *,
        scenario: str | None = None,
        bundle: ScenarioBundle | None = None,
        correlation_id: str | None = None,
    ) -> PortfolioReport:
        corr_id = correlation_id or new_correlation_id()
        target_scenario = (
            bundle.scenario if bundle else (scenario or self.settings.default_scenario)
        )
        t0 = time.perf_counter()

        self.logger.emit(
            "INFO",
            "portfolio_analysis_started",
            correlation_id=corr_id,
            fields={"scenario": target_scenario, "mode": self.settings.trading_mode},
        )

        try:
            loaded = bundle or self.adapter.load_scenario(target_scenario)
            directory = InstrumentDirectory(loaded.instruments)
            quotes = QuoteDirectory(loaded.quotes)

            consolidation = consolidate_holdings(loaded.snapshots, directory)
            breakdown_id = (
                f"expbrk:{target_scenario}:{loaded.reference_now.strftime('%Y%m%dT%H%MZ')}"
            )
            exposure = compute_exposure_breakdown(
                breakdown_id=breakdown_id,
                snapshots=loaded.snapshots,
                consolidation=consolidation,
                directory=directory,
                quotes=quotes,
                reference_now=loaded.reference_now,
                settings=self.settings,
                external_risk_signals=loaded.external_risk_signals,
            )

            generated_at = datetime.now(UTC)
            explanation = generate_verified_explanation(
                exposure,
                generated_at=generated_at,
                provider=self.explanation_provider,
            )

            # Record correctness diagnostics (e.g. deduplicated holdings, missing cost, partial)
            for gap in exposure.data_gaps:
                self.metrics.record_correctness_event(gap.code.value, 1)

            cov_ratio = (
                exposure.available_accounts / exposure.expected_accounts
                if exposure.expected_accounts > 0
                else 0.0
            )
            quote_ages = [
                h.valuation.age_seconds
                for h in exposure.holdings
                if h.valuation.age_seconds is not None
            ]
            max_quote_age = max(quote_ages) if quote_ages else None
            duration_ms = (time.perf_counter() - t0) * 1000.0

            self.metrics.record_request(
                correlation_id=corr_id,
                duration_ms=duration_ms,
                succeeded=True,
                coverage_ratio=cov_ratio,
                max_quote_age_seconds=max_quote_age,
            )

            self.logger.emit(
                "INFO",
                "portfolio_analysis_completed",
                correlation_id=corr_id,
                fields={
                    "scenario": target_scenario,
                    "coverage_status": exposure.coverage_status.value,
                    "available_accounts": exposure.available_accounts,
                    "expected_accounts": exposure.expected_accounts,
                    "data_gap_count": len(exposure.data_gaps),
                    "duration_ms": round(duration_ms, 3),
                },
            )

            return PortfolioReport(
                report_id=f"rep:{target_scenario}:{corr_id}",
                correlation_id=corr_id,
                scenario=target_scenario,
                execution_mode=TradingMode(self.settings.trading_mode),
                generated_at=generated_at,
                generated_at_ist=format_ist(generated_at),
                exposure=exposure,
                explanation=explanation,
                observability={
                    "correlation_id": corr_id,
                    "processing_duration_ms": round(duration_ms, 3),
                    "coverage_ratio": round(cov_ratio, 4),
                    "max_quote_age_seconds": max_quote_age,
                    "data_gap_codes": sorted({g.code.value for g in exposure.data_gaps}),
                },
            )

        except PortfolioIntelError as exc:
            duration_ms = (time.perf_counter() - t0) * 1000.0
            self.metrics.record_request(
                correlation_id=corr_id,
                duration_ms=duration_ms,
                succeeded=False,
                error_code=exc.code.value,
            )
            self.logger.emit(
                "ERROR",
                "portfolio_analysis_failed",
                correlation_id=corr_id,
                fields={"scenario": target_scenario, "error_code": exc.code.value},
            )
            raise
        except Exception:
            duration_ms = (time.perf_counter() - t0) * 1000.0
            self.metrics.record_request(
                correlation_id=corr_id,
                duration_ms=duration_ms,
                succeeded=False,
                error_code=ErrorCode.INVALID_INPUT.value,
            )
            raise

    def run_shock(
        self,
        shock: ScenarioShock,
        *,
        scenario: str | None = None,
        correlation_id: str | None = None,
    ) -> ScenarioResult:
        report = self.generate_report(scenario=scenario, correlation_id=correlation_id)
        return apply_scenario_shock(report.exposure, shock)

    def health_status(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "mode": self.settings.trading_mode,
            "read_only": True,
            "available_scenarios": list(self.list_scenarios()),
            "broker_capability_matrix": BROKER_CAPABILITY_MATRIX,
            "metrics": self.metrics.snapshot(),
        }
