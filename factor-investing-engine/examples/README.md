# Examples

Everything here comes from the committed synthetic dataset `syn-in-eq-3deb5199f0ad` and
`config/baseline.toml`. The dataset has factor premia planted by its generator; these are
research outputs on invented data, not investment advice.

| File | What it is |
| --- | --- |
| `sample_report/report.json` | The machine-readable result of `make report`: summary, performance, costs, milestone evidence, scenario checks, failure scenarios, walk-forward, sensitivity, factor definitions, assumptions, dataset description |
| `sample_report/report.md` | The same run as a short readable summary |
| `worked_example.py` | Rebuilds three figures of that run from the raw fixture rows |
| `worked_example.json` | Its output |

`make examples` refreshes all of them. `tests/contract/test_examples_contract.py` fails if
any of them stops matching what the code produces.

## The request

```bash
TRADING_MODE=fixture PYTHONPATH=src .venv/bin/python -m factor_engine report
```

with `config/baseline.toml` (SHA-256 in `worked_example.json` under `request`). The result
summary is INR 100,000,000.00 growing to INR 195,689,368.03 over 60 monthly rebalances.

## 1. A restated fundamental is not used before its release

The generator makes `SYN-EQ-0001` restate its quarter ending 2021-03-31. The original
figure was released on 2021-05-20; the restatement, with net profit 25% higher, was
released on 2021-09-20 at 12:30 UTC.

Earnings yield is trailing-four-quarter net profit divided by market capitalisation
(close × shares outstanding, 367,744,643 shares).

| | Signal 2021-08-31 | Signal 2021-09-30 |
| --- | --- | --- |
| Quarter to 2021-06-30 (paise) | 1,040,545,914,754 | 1,040,545,914,754 |
| Quarter to 2021-03-31 (paise) | 748,954,680,020 (revision 0) | 936,193,350,026 (revision 1) |
| Quarter to 2020-12-31 (paise) | 683,091,525,269 | 683,091,525,269 |
| Quarter to 2020-09-30 (paise) | 500,702,016,609 | 500,702,016,609 |
| Trailing net profit (paise) | 2,973,294,136,652 | 3,160,532,806,658 |
| Close | INR 989.70 | INR 946.25 |
| Market cap (paise) | 36,395,687,317,710 | 34,797,836,843,875 |
| Earnings yield | 0.081694 | 0.090826 |

On 2021-08-31 the restatement existed in the dataset but had not been released, so the
original March figure is used. The quarter to 2020-09-30 is also a restated row, but that
restatement was released on 2021-04-13, before both signals, so both use it. The script
checks that its recomputed yield equals the engine's `FactorObservation` value.

## 2. The first rebalance reconciles to the paisa

The signal of 2019-12-31 is filled at the close of 2020-01-01: 20 buys from INR 10 crore of
cash.

| Item | Paise |
| --- | --- |
| Cash before | 10,000,000,000 |
| Buys | 9,974,126,430 |
| Sells | 0 |
| Brokerage (0.03%) | 2,992,239 |
| Exchange transaction charge (0.00325%) | 324,158 |
| SEBI fee (0.0001%) | 9,973 |
| GST (18% of the three above) | 598,747 |
| STT (0.1%) | 9,974,126 |
| Stamp duty on buys (0.01%) | 997,412 |
| Slippage (0.1%) | 9,974,126 |
| **Total costs** | **24,870,781** |
| Cash after = 10,000,000,000 − 9,974,126,430 − 24,870,781 | 1,002,789 |
| NAV after = 10,000,000,000 − 24,870,781 | 9,975,129,219 |

Each component is rounded to whole paise per trade and then summed, which is why the totals
differ by a paisa or two from the rate applied to the total. The largest fill is 20,997
shares of `SYN-EQ-0049` at INR 380.10, which is 798,095,970 paise. One-way turnover is
buys ÷ 2 ÷ NAV = 49.87%. The rates are those of the fixture's cost schedule for that date
and are illustrative, not a statutory or broker reference.

## 3. Weights and caps on the demo date

On 2021-06-30 the target portfolio has 20 holdings. Five sit exactly at the 8% name cap
(80,000 ppm each). The largest sector, `INFRA`, is at 195,238 ppm against a 200,000 ppm
cap. Weights sum to 1,000,000 ppm with no cash, and the planned one-way turnover is 13.80%
against a 15% cap.

## Reading the sample report

- `summary`, `performance`, `costs_and_turnover`: the headline figures.
- `milestones`: for each of M1 to M5, the stage's result next to the baseline it builds on.
- `scenario_checks`: the five checks required by the plan, each with its evidence.
- `failure_scenarios`: five broken requests and the error code each was refused with.
- `walk_forward`, `sensitivity`, `exposure`, `drawdown`: milestone M5.
- `factor_definitions`, `assumptions`, `config`, `dataset`: what the numbers rest on.

Out of sample, the baseline trailed the synthetic benchmark in two of the three test years,
and most sensitivity variants returned more than the baseline over the full period. Both
facts are in the report and are not smoothed over here.
