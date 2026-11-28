# Factor engine report

> Research output on a synthetic dataset with planted factor premia. Simulated fills only; no orders were placed and no broker was contacted. Not investment advice and not evidence of profitability.

- Report ID: `rpt_e2f459ba6c3587c8` (schema 1.0.0)
- Dataset: `syn-in-eq-3deb5199f0ad` (synthetic, seed 20261128)
- Configuration SHA-256: `e75d7769d70db2bfeaf311c2d5dcddf07934d0c549ee31b0c7897ff9c874bf4b`
- Period: 2020-01-01 to 2024-12-31, 60 monthly rebalances
- Capital: INR 100000000.00 -> INR 195689368.03
- Scenario checks passed: 5 of 5

## Performance

| Series | Total return | Annualised | Volatility | Max drawdown |
|---|---:|---:|---:|---:|
| Strategy, net of costs | 95.69% | 14.51% | 16.92% | -28.54% |
| Strategy, gross of costs | 103.89% | 15.46% | 16.92% | -28.50% |
| Benchmark SYNCAP_TR (synthetic) | 83.37% | 13.01% | 18.57% | -32.89% |
| Equal-weight eligible universe, gross | 80.10% | 12.60% | 17.45% | -31.46% |

Against the benchmark: active total return 12.32%, tracking error 6.53%, information ratio 0.16, beta 0.85.

## Costs and turnover

- Total cost: INR 6083936.32 over 1285 simulated trades (24.7 bps of traded notional)
- Mean one-way turnover per rebalance after funding: 13.24%

## Scenario checks

| Check | Result |
|---|---|
| A restated fundamental is not used before its release time. | PASS |
| Long-only weights plus cash sum to exactly 100% and respect name and sector caps. | PASS |
| Ranks do not change when descriptors are expressed in different valid units. | PASS |
| Costs and turnover reconcile to the paisa: initial capital + price P&L - costs = final NAV, and every rebalance ledger balances. | PASS |
| Missing values stay missing with a reason code; instruments below the coverage minimum are unranked and never enter the portfolio; imputation is flagged. | PASS |

## Walk-forward

Selection metric: `information_ratio`; train 24 months, test 12 months.

| Fold | Test window | Selected variant | Rank in test | Selected net | Baseline net | Benchmark | Baseline max DD |
|---:|---|---|---:|---:|---:|---:|---:|
| 1 | 2022-01-03 to 2022-12-30 | `turnover_uncapped` | 4 of 10 | 5.78% | 2.26% | 4.67% | -14.13% |
| 2 | 2023-01-02 to 2023-12-29 | `equal_weighted` | 2 of 10 | 22.66% | 17.47% | 33.28% | -10.93% |
| 3 | 2024-01-01 to 2024-12-31 | `universe_wide_zscores` | 2 of 10 | 12.13% | 10.64% | 2.95% | -8.25% |

Stitched out-of-sample return: selected 45.49%, baseline 32.90%, benchmark 43.62%.

## Sensitivity (full period)

| Variant | Total return | Active vs benchmark | Info ratio | Max drawdown | Mean turnover | Cost (INR) |
|---|---:|---:|---:|---:|---:|---:|
| `baseline` | 95.69% | 12.32% | 0.16 | -28.54% | 13.24% | 6083936.32 |
| `costs_doubled` | 87.76% | 4.39% | 0.03 | -28.58% | 13.23% | 11888333.65 |
| `equal_weighted` | 113.08% | 29.71% | 0.45 | -30.13% | 7.10% | 3465972.78 |
| `no_retention_buffer` | 98.04% | 14.67% | 0.19 | -28.79% | 14.70% | 6665175.46 |
| `no_winsorisation` | 103.21% | 19.85% | 0.27 | -28.79% | 13.80% | 6370889.91 |
| `top_15` | 100.45% | 17.08% | 0.22 | -28.17% | 12.20% | 5646488.66 |
| `top_30` | 98.96% | 15.59% | 0.23 | -29.46% | 13.12% | 6015055.23 |
| `turnover_cap_10pct` | 95.83% | 12.46% | 0.16 | -28.52% | 9.72% | 4506837.02 |
| `turnover_uncapped` | 101.60% | 18.24% | 0.25 | -28.54% | 15.03% | 7093346.21 |
| `universe_wide_zscores` | 110.90% | 27.53% | 0.38 | -28.56% | 12.87% | 5923164.89 |

## Mean active factor exposure (group score units)

| Factor group | Mean | Min | Max |
|---|---:|---:|---:|
| momentum | 0.47 | 0.08 | 0.79 |
| quality | 0.45 | 0.13 | 0.72 |
| size | 0.75 | 0.53 | 0.96 |
| value | 0.28 | 0.00 | 0.62 |
| volatility | 0.60 | 0.32 | 0.78 |

## Failure scenarios

| Scenario | Expected | Observed |
|---|---|---|
| Decision time moved to 09:15 IST, before the close whose price the signal reads | `LOOKAHEAD_VIOLATION` | `LOOKAHEAD_VIOLATION` |
| Ten names under an 8% name cap cannot be fully invested | `INFEASIBLE_CONSTRAINTS` | `INFEASIBLE_CONSTRAINTS` |
| TRADING_MODE=live_read_only requested (not implemented) | `MISSING_CAPABILITY` | `MISSING_CAPABILITY` |
| Dataset manifest does not declare the data synthetic | `PERMISSION_DENIED` | `PERMISSION_DENIED` |
| One closing price altered after the manifest was written | `INVALID_INPUT` | `INVALID_INPUT` |

Full detail, assumptions and factor definitions are in `report.json`.
