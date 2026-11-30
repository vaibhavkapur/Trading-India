# Demonstration guide

Three terminal walkthroughs run on the real stack: `make demo` (cash-equity workflow), `make demo-faults` (duplicate submit, matcher outage, restart, kill switch) and `make demo-research` (portfolio, research, quant and options jobs). The screens below show the same workflows in the workstation.

Recorded from the real fixture stack while the browser test suite (`make ui-e2e`) was driving the workstation in Chrome. Every screen shows synthetic data; no broker, exchange or language model was contacted and no live order exists.

The same frames play as one animation in [screenshots/demo.png](screenshots/demo.png) (animated PNG, 16 frames, 3 s each). It is a sequence of real screens, not a screen video: transitions between screens are not captured.

Regenerate: `python3 scripts/ui_e2e.py --frames && python3 scripts/make_demo.py`.

## 1. Overview

Mode, scenario clock, kill switch, ledger imbalance and the 30 components with their evidence-derived status. The clock moves only when asked.

![Overview](screenshots/01-overview.png)

## 2. Market watch

Quotes per broker source with age and quality; a missing side stays missing.

![Market watch](screenshots/02-market-watch.png)

## 3. Multi-broker portfolio and consolidated risk

Broker-read snapshots and the paper book are separate namespaces; consolidated risk states which accounts it could not cover.

![Multi-broker portfolio and consolidated risk](screenshots/03-portfolio-risk.png)

## 4. Agent: clarification

FIXCO is listed on two venues, so the planner asks instead of choosing.

![Agent: clarification](screenshots/04-agent-clarification.png)

## 5. Agent: cited research and a typed draft

Filing evidence with source revision and publication time, and a draft that is neither a proposal nor an order. The agent has no write tools.

![Agent: cited research and a typed draft](screenshots/05-agent-draft-with-evidence.png)

## 6. Approval ticket: deterministic preview

Exact terms, terms hash, fee estimate and every check with its evidence reference.

![Approval ticket: deterministic preview](screenshots/06-ticket-preview.png)

## 7. Approval ticket: approved

The owner approved these exact terms; the single-use approval has an expiry. Nothing is dispatched yet.

![Approval ticket: approved](screenshots/07-ticket-approved.png)

## 8. Simulated order filled

Fills come from the paper matcher as the scenario clock advances. They are not exchange executions.

![Simulated order filled](screenshots/08-order-filled.png)

## 9. A rejected preview

A proposal that fails a check lists its reasons and cannot be approved.

![A rejected preview](screenshots/09-ticket-rejected.png)

## 10. Amendment is cancel-and-replace

A working order is never modified in place. Once it is closed, new terms can be proposed for the remainder.

![Amendment is cancel-and-replace](screenshots/10-order-cancelled-replace-form.png)

## 11. The replacement needs its own approval

New terms, new terms hash, new approval. The old approval is useless for it.

![The replacement needs its own approval](screenshots/11-replacement-needs-approval.png)

## 12. Quant research: allowlisted job

A bounded tick replay with injected faults, stored as a research-only result with a manifest.

![Quant research: allowlisted job](screenshots/12-research-tick-replay.png)

## 13. Post-trade reconciliation

A synthetic contract note with one charge changed by 3 paise produces a recorded break, not a silent correction.

![Post-trade reconciliation](screenshots/13-reconciliation-break.png)

## 14. Kill switch

While active, no new proposal can be approved or dispatched; working orders are not silently cancelled.

![Kill switch](screenshots/14-kill-switch-active.png)

## 15. Connections

Four synthetic broker accounts with their grants and capabilities.

![Connections](screenshots/15-connections.png)

## 16. Uncertain acknowledgement

With the matcher stopped the order is UNKNOWN: reservation kept, no fill invented, no blind resend. It is resolved from the matcher's evidence when it returns.

![Uncertain acknowledgement](screenshots/16-order-outcome-unknown.png)
