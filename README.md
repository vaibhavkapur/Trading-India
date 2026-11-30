# Trading India

Thirty projects explore how orders, quotes, positions, and fees move through Indian trading systems. The demos use synthetic NSE and BSE data and model workflows across Zerodha, Groww, Upstox, and Dhan. Each project can be run from its own directory. A thirty-first project, the [Indian Agentic Trading Platform](indian-agentic-trading-platform/), integrates all thirty into one offline, approval-gated paper-trading workflow with a web workstation.

## Getting started

Start with the Market Microstructure Lab. Its offline demo uses Python 3.9 or later and Make to replay a short order book and measure the spread and depth at each quote.

```bash
git clone https://github.com/vaibhavkapur/Trading-India.git
cd Trading-India/market-microstructure-lab
make setup
make demo
make test integration-test
```

In the first continuous-session quote, the best bid is ₹100.00 and the best ask is ₹100.05, giving a five-paise spread. The next quote has no ask, so the spread is reported as `null`. Follow both observations in the [input fixture](market-microstructure-lab/fixtures/hand-book.v1.json) and compare them with the [validation results](market-microstructure-lab/examples/validation.v1.json).

## Projects

### Flagship integration

- [Indian Agentic Trading Platform](indian-agentic-trading-platform/) — Offline paper-trading workflow that calls the thirty projects below through adapters: multi-broker portfolio reads, cited research, an agent that only drafts, a deterministic preview with fee, route, risk and compliance checks, owner approval of the exact terms, one simulated execution path with partial fills, a double-entry ledger, reconciliation, and a hash-chained audit trail, with a ten-view web workstation.

```bash
cd Trading-India/indian-agentic-trading-platform
./scripts/run_demo.sh
./scripts/run_tests.sh
```

Unlike the standalone projects, the flagship builds private copies of all thirty components on first run (Go 1.27, Python 3.9 and 3.12, Node 20, and Docker for PostgreSQL). Its integrations are fixture-verified only: real sibling code on one shared synthetic scenario, never broker or exchange connectivity. The [integration inventory](indian-agentic-trading-platform/docs/integration_inventory.md) and [validation summary](indian-agentic-trading-platform/reports/validation.md) record what was and was not verified.

### Brokerage and execution

- [Multi-Broker Trading Gateway](multi-broker-trading-gateway/) — Validates delivery limit orders, records each intent before dispatch, and exposes a resumable order stream.
- [Smart Order Router](smart-order-router/) — Compares eligible brokers and venues using quote freshness, fees, available margin, and broker health. Records the reason for each paper route.
- [Broker API Performance Benchmark](broker-api-benchmark/) — Measures read latency, quote freshness, and streaming behavior under repeatable broker delays and failures.
- [Order Management System](order-management-system/) — Journals paper order decisions and fills, queues broker commands, and rebuilds the blotter after a restart.
- [Broker Authentication Gateway](broker-authentication-gateway/) — Validates login callbacks, encrypts broker sessions, and issues scoped handles to adapters.
- [Trading Terminal](trading-terminal/) — Displays quotes and account state and walks an operator through previewing and approving a paper order.
- [Trade Settlement and Reconciliation](trade-settlement-reconciliation/) — Matches trades against broker statements and surfaces settlement discrepancies for review.

### Research and portfolio agents

- [Multi-Broker MCP Gateway](multi-broker-mcp-gateway/) — Exposes read-only tools for holdings, available cash, quotes, and positions across authorized accounts.
- [Agentic Trading Platform](agentic-trading-platform/) — Drafts paper orders from research and requires approval of the exact terms before simulated dispatch.
- [Financial Research Agent](financial-research-agent/) — Produces company briefs with citations to the filing revisions available at the requested time.
- [Portfolio Intelligence Agent](portfolio-intelligence-agent/) — Consolidates holdings across accounts and explains overlap, exposure, and profit or loss where cost basis is available.
- [Options Strategy Assistant](options-strategy-assistant/) — Resolves hypothetical NIFTY option legs and calculates expiry payoffs and portfolio Greeks.
- [Market Intelligence Agent](market-intelligence-agent/) — Builds dated market briefs from synthetic bulletins, disclosures, and releases, with a source passage for each headline.

### Quantitative research and simulation

- [Equity Backtesting Platform](equity-backtesting-platform/) — Replays cash-equity strategies with trading calendars, corporate actions, delistings, and trading charges.
- [Statistical Arbitrage Engine](statistical-arbitrage-engine/) — Tests mean-reversion pairs on successive time windows with explicit borrow and trading costs.
- [Factor Investing Engine](factor-investing-engine/) — Ranks equities on point-in-time factors and evaluates constrained long-only portfolios after rebalancing costs.
- [NSE–BSE Price Discrepancy Monitor](nse-bse-price-monitor/) — Compares both directions of a cross-venue spread using displayed size, fees, and quote age.
- [Market Regime Detection](market-regime-detection/) — Replays daily sessions and compares model scores with a threshold rule for bull, bear, and range conditions.
- [Paper Trading Platform](paper-trading-platform/) — Simulates fills and posts them to a virtual account with a double-entry ledger.

### Derivatives

- [Options Intelligence Platform](options-intelligence-platform/) — Displays a NIFTY option chain with quote quality, open-interest changes, Greeks, and expiry payoffs.
- [F&O Margin Optimization](fo-margin-optimization/) — Estimates margin for an options basket, compares it with a broker-preview fixture, and ranks affordable hedges.
- [Options Backtesting Engine](options-backtesting-engine/) — Replays multi-leg strategies against the contracts and quotes visible at each decision, including partially filled positions.
- [Volatility Surface Engine](volatility-surface-engine/) — Fits implied volatility across strikes and expiries and reports surface quality.

### Market data

- [Market Data Aggregator](market-data-aggregator/) — Normalizes synthetic broker quotes while preserving listing identity, timestamps, and gaps in the source data.
- [Market Microstructure Lab](market-microstructure-lab/) — Measures spreads, midpoints, depth imbalance, and quote arrival rates from order-book snapshots.
- [Instrument Master Service](instrument-master-service/) — Resolves broker tokens and exchange listings as of a given date and surfaces ambiguous symbols.
- [Tick Data Replay Engine](tick-data-replay-engine/) — Records and replays tick streams for repeatable offline experiments.

### Risk, compliance, and financial operations

- [SEBI Retail Algo Compliance Engine](sebi-algo-compliance-engine/) — Evaluates synthetic orders against versioned policy rules and records the decision for review.
- [Cross-Broker Portfolio Risk](cross-broker-portfolio-risk/) — Combines position snapshots to measure concentration, stress losses, and limit usage, with warnings for incomplete inputs.
- [Trading Tax and Cost Engine](trading-tax-cost-engine/) — Calculates dated brokerage and statutory charges, reconciles contract notes, and prepares realized profit and loss by financial year.

Each project directory includes its own README, architecture notes, and runbook. The [original implementation plan](PLAN.md) records the shared engineering contract, provider references, and proposed build order.
