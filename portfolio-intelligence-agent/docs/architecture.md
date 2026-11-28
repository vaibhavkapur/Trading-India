# Architecture — Indian Portfolio Intelligence Agent

## 1. Pipeline Overview

The service follows a strict unidirectional, pure-core pipeline separating ingestion adapters from deterministic domain logic:

1. **Adapters (`src/portfolio_intel/adapters/`)**
   - `FixturePortfolioAdapter`: Loads versioned synthetic manifests, account snapshots (`pia.account_snapshot.v1`), NSE/BSE instrument master (`pia.instrument_master.v1`), and market quotes (`pia.quote_bundle.v1`) completely offline.
   - Sibling contract translators: `translate_cbpr_snapshot` (`cbpr.broker_snapshot.v1`) and `translate_mcp_gateway_fixture` (`fixture/v1`) normalize prerequisite project payloads without requiring full platform deployment.
   - `ReadOnlyTransportGuard`: Enforces read-only operations, explicit consent, HTTPS + host allowlist (`PIA_ALLOWED_HOSTS`), credential presence, timeouts, and bounded retries for safe GETs only. Any order, payout, transfer, or pledge operation raises `CapabilityError(ErrorCode.WRITE_OPERATION_DENIED)`.

2. **M1 Normalization (`src/portfolio_intel/domain/normalization.py`)**
   - Validates explicit schema versions and exact `Decimal` monetary inputs.
   - Separates delivery holdings (`free_quantity`, `pledged_quantity`), open derivatives (`PositionSnapshot` with explicit `lot_size` and `quantity_unit`), and account cash (`CashSnapshot`).
   - Rejects derivatives placed inside the holdings array and preserves `average_cost_inr=None` rather than coercing unknown cost basis to zero.
   - Persists all timestamps in timezone-aware UTC while providing `Asia/Kolkata` (IST) presentation formatting.

3. **M2 ISIN Consolidation (`src/portfolio_intel/domain/consolidation.py` & `isin.py`)**
   - Validates every ISIN using ISO 6166 format + Luhn check-digit verification.
   - Deduplicates within-account duplicate holding identifiers (`holding_id` collisions and same-account NSE/BSE demat mirror rows) and records `DUPLICATE_HOLDING_ID` diagnostics so duplicates never double-count.
   - Merges fungible cash equities across different brokerage accounts and venues (NSE/BSE) under their canonical ISIN while preserving a complete `LineageEntry` trail per account and venue.

4. **M3 Deterministic Analytics (`src/portfolio_intel/domain/analytics.py`)**
   - Marks holdings and open derivatives with `Valuation(as_of, confidence)` using `LAST` or `MID` quotes, flagging stale quotes (`STALE_QUOTE`, `ConfidenceLevel.LOW`) and missing quotes (`MISSING_VALUATION`, `ConfidenceLevel.UNAVAILABLE`).
   - Computes exact `Decimal` (paise-quantized) totals for free equity, pledged equity, available cash, utilized margin, and separate derivatives gross/net notional.
   - Computes unrealized P&L strictly on lots/holdings with known cost basis and valuation. Holdings with missing or partial cost basis have `unrealized_pnl_inr=None` and emit explicit `MISSING_COST_BASIS` data gaps.
   - Computes HHI (0–10,000 scale), effective positions, top-1/top-3/top-5 concentration weights, cross-account overlap splits, risk signals, Polars sector summary verification, and optional hypothetical equity shock analysis (`apply_scenario_shock`).

5. **M4 Evidence-Bound Explanation (`src/portfolio_intel/domain/explanation.py`)**
   - Extracts atomic `EvidenceFact` entries from `ExposureBreakdown`.
   - Synthesizes structured `ExplanationClaim` entries referencing explicit `evidence_fact_ids`.
   - Passes every draft explanation through `verify_explanation_grounding`, which verifies fact citations, checks every `INR <amount>` cited in claims against referenced facts, blocks prohibited investment/trade advice, and asserts all `ExposureBreakdown.data_gaps` are preserved verbatim.

6. **Services & Observability (`src/portfolio_intel/services/` & `observability.py`)**
   - `PortfolioIntelligenceService`: Orchestrates the pipeline with correlation IDs, JSON redacted structured logs (`redact_value` strips bearer tokens, client IDs, PAN literals, and email addresses), and `MetricsRegistry`.
   - `api.py`: FastAPI REST API + offline static HTML explorer (`web/index.html`).
   - `cli.py`: Reproducible CLI (`demo`, `analyze`, `shock`).
