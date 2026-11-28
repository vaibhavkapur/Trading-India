# Indian Volatility Surface Engine

**Project:** 23/30 (`trading-india/volatility-surface-engine`)  
**Status:** MVP implemented (offline deterministic fixture mode; live broker reads remain unverified offline)  
**Stack:** Python 3.9+, NumPy, SciPy, Pydantic v2, FastAPI, Plotly  
**Pinned Foundation Reuse:** [`Trading-Derivatives/volatility-surface-engine`](https://github.com/vaibhavkapur/Trading-Derivatives/tree/main/volatility-surface-engine) (`MIT`, commit `dac17f72fd2a6f8a6cc7e79eac04f8f4e782ef23`)

Constructs transparent implied-volatility surfaces for Indian index options (`NSE:NIFTY` European CE/PE in INR), diagnoses static butterfly and calendar arbitrage violations without hiding them, quantifies sparse-expiry uncertainty, and exports interactive Plotly visualizations plus deterministic numerical reproduction bundles.

## Architecture Overview

```mermaid
flowchart LR
    A["Chain Snapshot (Fixture / Read-Only Adapter)"] --> B["M1: Indian Conventions & Quote Filters"]
    B --> C["M2: Bounded Black-76 IV Solver & Parity Checks"]
    C --> D["M3: Constrained SVI / PCHIP Smile Fit"]
    D --> E["M4: Arbitrage Diagnostics & Sparse Uncertainty"]
    E --> F["M5: FastAPI Service, Plotly Plots & Reproduction Bundle"]
```

## Quickstart (Offline, Deterministic)

```bash
cd volatility-surface-engine
make setup            # create .venv and install pinned dependencies (requires network once)
make test             # unit & contract tests (offline)
make integration-test # FastAPI integration & required acceptance scenarios (offline)
make lint             # ruff, format check, mypy, bandit, secret scan (offline)
make demo             # walk through clean, arbitrage-violation, and sparse scenarios
make report           # write reports/validation_report.json, validation_summary.md, and Plotly bundles
make serve            # start read-only FastAPI server on http://127.0.0.1:8023
```

## Supported Features (Implemented vs Planned)

### Implemented in MVP
- **M1 — Indian option conventions & eligibility (`domain/conventions.py`):** 15:30 IST (`10:00 UTC`) expiry close, `ACT/365F` year fraction, exact `Decimal` monetary/strike/tick-size validation (`0.05 INR` ticks), effective-dated instrument-master cross-checks, freshness filtering (`max_quote_age_seconds`), missing-price preservation (`None`, never coerced to `0`), put-call parity forward derivation/verification, and OTM wing selection.
- **M2 — Bounded Black-76 IV solver & pricing consistency (`domain/iv_solver.py`):** Reuses pinned `volatility_surface_engine.black76` safeguarded Newton-Raphson + Brent inversion with strict no-arbitrage bounds, vega floor, reprice residual verification, bid/ask IV spreads, and put-call parity residual diagnostics.
- **M3 — Per-expiry smile fitting (`domain/smile_fit.py`):** Constrained raw SVI calibration (reusing pinned `volatility_surface_engine.svi` with positivity, Lee wing, and Durrleman butterfly penalties) plus transparent shape-preserving PCHIP fallback for sparse slices (`3–4` quotes).
- **M4 — Arbitrage diagnostics & sparse-data uncertainty (`domain/diagnostics.py`):** Reports both pre-fit market-quote violations (call monotonicity, discrete butterfly convexity, raw calendar variance) and post-fit surface violations (Durrleman local density `g(k)`, normalized call butterfly convexity, calendar total-variance monotonicity). Flags sparse expiries and quantifies IV uncertainty via deterministic spread-perturbed bootstrap 95% confidence bands.
- **M5 — FastAPI service, Plotly plots, and numerical reproduction bundles (`services/`):** Read-only endpoints (`/health`, `/metrics`, `/capabilities`, `/v1/surfaces/build`, `/v1/surfaces/scenario/{scenario}`, `/v1/surfaces/{id}/query`, `/v1/surfaces/{id}/diagnostics`, `/v1/surfaces/{id}/plot`), strict `EXTRAPOLATION_REJECTED` default with explicit `extrapolated=true` opt-in labelling, 3D surface and 2D smile HTML/JSON plots, and SHA-256 hashed reproduction bundles.
- **Adapters & guardrails (`adapters/`):** Offline versioned fixture adapters compatible with prerequisite `instrument-master-service` and `market-data-aggregator` contracts; fail-closed read-only provider boundary with dated capability matrix, HTTPS host allowlist, bounded retries, credential redaction, and permanently blocked order/write tools.

### Planned / Out of Scope for MVP
- Live broker option-chain authentication and entitlement checks against Upstox/Zerodha/Dhan/Groww (explicitly **unverified** offline; `TRADING_MODE=fixture` is default).
- Constrained joint multi-expiry SVI/SSVI surface calibration and term-structure stress testing (Stretch goal, `plan.md` Section 8).
- BSE index options (`SENSEX`, `BANKEX`) and single-stock F&O extensions beyond `NSE:NIFTY`.
- Live order execution, funds transfer, or commercial data redistribution (prohibited by repository contract).

## Scope Limits & Disclaimers

- **Offline synthetic data only:** All fixtures in `fixtures/v1/` are synthetically generated (`scripts/generate_fixtures.py`). No real broker account, live market feed, or proprietary data is included.
- **Research & diagnostics only:** Outputs are analytical surface diagnostics, not investment advice, pricing guarantees, or trade recommendations.
- **Unverified live broker integrations:** Broker adapters are verified solely through offline contract tests and mocked transports; live endpoints have not been called.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Reuse Register](docs/assumptions.md)
- [Implementation Plan](plan.md)
- Run `make report` to generate the validation summary at `reports/validation_summary.md`.
