# ADR-011 — Long-lived adapter workers; local performance baseline

**Status:** accepted

## Context
The plan proposes local targets (section 11) and asks for a measured baseline, revising the targets by ADR if needed. The first baseline, with one Python process per adapter call and one transaction per market event, missed two of them: deterministic preview p95 was about 830 ms against 200 ms, and the market pump applied about 380 events/s against 1,000.

## Decision
1. **Adapter workers.** `adapter.py worker` is a long-lived form of the same adapter: one `{"op", "request"}` JSON object per stdin line, one envelope per stdout line, until EOF. Ops, envelopes, hashes and error codes are identical to one-shot invocation. The coordinator keeps up to four idle workers per component (`internal/adapter.Exec.Workers`); `IATP_ADAPTER_WORKERS=0` turns them off. A worker that times out, crashes or breaks the protocol is killed, never reused. `build`, `project`, `start` and `stop` always run as their own process.
2. **Persistent component drivers.** Inside a worker, the two components driven through their own Python environment (cross-broker-portfolio-risk, trading-tax-cost-engine) keep that interpreter alive. Each request carries its environment, which the driver applies before building the component's objects, so the component reads the settings a fresh process would.
3. **Concurrent preview checks.** The checks that do not depend on the fee estimate (consolidated risk, compliance, the trading terminal's second opinion) run concurrently with it. Decisions are appended in a fixed order afterwards, so the proposal document does not depend on which call returned first.
4. **Chunked market events.** While no order is working anywhere, the pump applies runs of up to 50 events in one transaction: each event is still recorded and applied exactly once, and the clock and cursor move in the same transaction. As soon as an order is working, events are applied one at a time and every quote is offered to the paper matcher in order.

## Evidence
- Every adapter's contract tests include a worker run compared with one-shot calls (`serve_worker_matches_one_shot`, attached by `make integration-test`); the two driver-backed adapters compare full results and output hashes across repeated and interleaved requests.
- `internal/adapter` `TestWorkerPoolMatchesOneShot`; `internal/coordinator` `TestMarketChunkAppliesEachEventOnce`; `make replay-check` (identical canonical economic result across two runs).
- Measured numbers are in `reports/bench.json` and `reports/validation.md`. They are single-host measurements of a synthetic stack.

## Consequences and limits
- The targets stand as proposed, and this machine sits at their edge rather than clearly inside them. Two runs after these changes: preview p95 169 ms and 202 ms (target 200 ms; p50 about 130 ms both times); pump 1,210–1,430 events/s in one run and 960–1,300 in the other (target 1,000). `reports/bench.json` holds the latest run and states met or not met for that run only. None of this is a production claim.
- The pump target is "1,000 events/s for 60 s". The scenario stream holds 2,062 events, so throughput is measured over three 300-event batches, not sustained for 60 s. With a working order the pump is far slower by design, because each quote is a call to the matcher.
- The first call to a component after start-up still pays an interpreter start; cold start is not included in the warm figures.
- The orchestrator and the research worker still call adapters one process per call.
