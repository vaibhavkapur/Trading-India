# Assumptions and decisions made during implementation

Things the plan left open, or that the source audit forced, and what was chosen. Each can be revisited.

## Placement

- The project lives at `Trading-India/indian-agentic-trading-platform/`, next to the 30 components. The sibling root is `..` by default; set `TRADING_INDIA_ROOT` only to run it against a checkout somewhere else.
- It was developed in a standalone directory against a separate Trading-India checkout and then moved in. No sibling directory is modified by it: components are built from copies under `.build/`, and CI checks that the sibling trees are untouched.

## Scenario

- **FIXCO on 2026-11-27 is the execution universe.** The OMS and gateway compile in a catalog of two FIXCO listings and a fixed session date. The scenario adopts them rather than patching those components. DEMOBANK, DEMOSTEEL, DEMOTECH and 56 generated names are research and portfolio only.
- FIXCO's Upstox instrument key contains `INE000F01001`, which fails the ISIN check digit. The scenario's canonical ISIN is `INE000F01003`; the key is treated as an opaque broker token.
- Scenario dates are in the past (the instrument master rejects effective dates later than the wall clock).
- The options chain is a separate research dataset with its own as-of (2026-11-23T04:30:02Z, the F&O margin component's replay clock). Its premiums come from a simple deterministic formula that is not parity-consistent; the options components report that as native diagnostics.
- Fee rates, risk thresholds and rate windows in `policy.json` are invented.

## Authority and policy

- The flagship coordinator owns reservations, idempotency, single use of approvals and recovery, because no sibling provides them across components (ADR-004, ADR-006).
- The approval gate, compliance engine, router and terminal each have their own policy and fee model. Where they disagree with the scenario policy the stricter outcome applies and the disagreement is listed in the integration matrix. In particular the gate denies a limit more than 300 bps from its clock-start price.
- **Quote source.** A price-dependent decision uses the quote from the account's own broker source. Through the real aggregator only the Zerodha wire format carries bid and ask, so the Upstox paper account cannot get a preview. Using another source's quote for it was rejected as mixing sources silently.
- **Cross-broker coverage.** The scenario leaves one account without a positions feed, so consolidated limits are never fully evaluable. `configs/fixture.json` sets `cross_broker_coverage: "disclose"`: the limit is recorded on the proposal as unavailable (never as passed) and listed in its limitations. `"required"` rejects every proposal until coverage is complete; `configs/paper.json` uses it.
- **Unknown outcome.** When the matcher is reachable and does not hold an order whose dispatch was uncertain, that is treated as definitive non-acceptance and one re-dispatch under the same idempotency keys is allowed while the signed command is still valid.
- **Rate gate.** The scenario's windows apply per account and, with the same numbers, across all of an owner's accounts.
- Amendments are not implemented; cancel and a fresh proposal is the only way to change terms.

## Agent

- The planner is project 9's deterministic rule planner. An optional provider interface exists (ADR-012) with one offline implementation that replays hand-written answers; no language model is called. Any other provider name makes the orchestrator refuse to start.
- The planner does not parse accounts or the `DELIVERY` default. The orchestrator resolves a broker word against the workspace's own active connections and assumes `DELIVERY` (the only supported product), stating the assumption in its reply.
- Agent sessions are held in memory by the orchestrator and end when it restarts.

## Engineering

- Adapters are Python 3.9 standard-library scripts invoked as subprocesses. This keeps the boundary uniform and language-neutral. One process per call costs roughly 50–150 ms, so the coordinator keeps long-lived workers of the same adapters (ADR-011; see `reports/bench.json`).
- Component environments are isolated under `.build/` (Go binaries from copied sources; one venv per Python component from its own pins). One component's lockfile (trading-tax-cost-engine) was not installable as written and several ship none; each adapter records what it pinned instead.
- The browser UI is tested by `make ui-e2e`: playwright-core driving the installed Chrome against the real stack (no browser is downloaded). It is one desktop viewport in one browser; there is no cross-browser, mobile or screen-reader testing.
- Order amendment is cancel-and-replace: a closed order's remainder can be re-proposed with new terms that need their own approval. A working order is never modified in place.
- `sandbox` and `live_read_only` are not implemented at all, so scenario E27 has nothing to test beyond the refusal to start.
