# Indian Market Regime Detection Engine

Replay a synthetic Indian cash-market panel one session at a time. At 15:35 IST the engine publishes a bear, range, bull or unknown state, its three model scores when available, and the model version that produced them. A threshold rule runs alongside the rolling model on the same features.

## Quickstart

From this directory, with Python 3.9+ and Make, run:

```sh
make setup demo
make test integration-test
make report
```

The runtime uses the Python standard library. The demo shows a low-confidence decision and replays a missing final close. The full report is written atomically to `build/regime-report.json`. To run formatting, static security checks and the rest of CI locally, install the pinned development tool with `make setup-tools`, then run `make ci`. Offline installation is described in the [runbook](docs/runbook.md).

## Reading the result

The default fixture has 360 weekday sessions, five synthetic NSE/BSE cash equities and one synthetic index. After five feature warmup sessions and 96 training sessions, 259 holdout decisions remain. On seed 1807 the rolling model recovered **239/259 (92.28%)** of the generator's states, including 12 abstentions in the denominator. The threshold rule recovered **236/259 (91.12%)**. Range was the hardest state for the model, with 69 of 88 range sessions correctly classified.

On 10 June 2024, the largest score was 0.558210 for bear, below the configured 0.70 floor. The published state was `unknown`, with all three scores retained. On 23 April 2025, the trailing eight-session average of realized volatility was 1.527 training standard deviations above its reference mean, crossing the 1.5 drift threshold. [Recorded example and validation evidence](examples/validation.json)

```text
fixture recipe or versioned cash panel
                 |
         session cutoff + freshness
                 |
        trailing feature vectors --------> threshold rule
                 |                               |
       preceding-window fit + scale              |
                 |                               |
       aligned scores + abstention               |
                 |                               |
                 +--------> walk-forward report <+
                              |        |
                        input drift    next-session paper sensitivity
```

The report includes transition counts, mean state durations, first-half and second-half stability, three paper exposure policies, a transaction-cost sweep and input coverage. Use `--as-of` for an inclusive decision cutoff:

```sh
PYTHONPATH=src python3 -m india_regime run \
  --as-of 2024-06-10T10:05:00Z --output build/as-of.json
```

## Scope

The implemented MVP covers offline fixture replay, the four versioned research contracts and all five milestones. Scores are soft cluster memberships. The fixture deliberately cycles through trends. It supplies a reproducible accuracy check and does not establish expected accuracy or returns on Indian markets. Broker access, licensed feeds and live trading are outside this implementation.

- [Architecture, formulas and contracts](docs/architecture.md)
- [Setup, replay, diagnostics and recovery](docs/runbook.md)
- [Source review, assumptions and extension boundaries](docs/assumptions.md)
- [Implementation plan and acceptance gates](plan.md)
