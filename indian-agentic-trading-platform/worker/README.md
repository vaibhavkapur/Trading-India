# Research worker

The worker process is `cmd/worker` (Go). It claims queued jobs from `analytics.research_jobs`, runs the single adapter op named by the job's
template under that template's time budget, and stores the result as `StrategyRun/v1`. It has its own identity, no approval key, no broker
credential and no order path.

- Allowlist and parameter rules: `internal/coordinator/research.go` (`Templates`).
- The engines themselves are the sibling components, reached through `adapters/<component>/` (job ops such as `backtest`, `pairs`,
  `factor_portfolio`, `surface`). Their isolated Python environments live under `.build/<component>/venv`.
- A failed, timed-out or cancelled job is stored with its error and no result.
