# Example reports, explained from the fixtures

`risk_report.baseline.json` and `risk_report.degraded.json` are the engine's output for
the two shipped scenarios (`make examples` regenerates them; a test fails if they drift).
This page derives the main baseline figures by hand from the files in `fixtures/`, so
each number can be traced to its inputs. All amounts are INR. Everything is synthetic.

`make demo` prints the same content as text.

## Inputs

Valuation time: 2026-11-27 15:00 IST. Prices from `market/quotes_baseline.v1.json`:

| Instrument | Last | Bid / Ask | Lot |
|---|---:|---|---:|
| SYNBANK (NSE) | 1500.00 | 1499.50 / 1500.50 | 1 |
| SYNBANK (BSE) | 1499.00 | 1498.00 / 1500.00 | 1 |
| SYNENRG | 2400.00 | 2399.00 / 2401.00 | 1 |
| SYNTECH | 3200.00 | 3199.00 / 3201.00 | 1 |
| SYNPHAR | 800.00 | none | 1 |
| SYN50 index | 24000.00 | none | |
| SYN50 Dec future | 24100.00 | 24099.00 / 24101.00 | 50 |
| SYN50 Jan future | 24220.00 | 24218.00 / 24222.00 | 50 |
| SYNBANK Dec future | 1508.00 | 1507.50 / 1508.50 | 400 |
| SYN50 Dec 24500 call | 210.00 | 209.00 / 211.00 | 50 |
| SYN50 Dec 23500 put | 150.00 | 149.00 / 151.00 | 50 |

## Positions and notionals (M1, M2)

`notional = qty × multiplier × price`. Options use the underlying spot (24000.00).

| Account | Kind | Instrument | As reported | qty × mult | Price | Notional |
|---|---|---|---|---|---:|---:|
| zerodha | HOLDING | SYNBANK NSE | 200 free | 200 × 1 | 1500.00 | 300,000.00 |
| zerodha | PLEDGED_COLLATERAL | SYNBANK NSE | 100 pledged | 100 × 1 | 1500.00 | 150,000.00 |
| zerodha | HOLDING | SYNENRG | 150 free | 150 × 1 | 2400.00 | 360,000.00 |
| zerodha | FUTURE | SYN50 Dec | +100 units, lot 50 | 2 × 50 | 24100.00 | 2,410,000.00 |
| zerodha | OPTION | SYN50 Dec 24500 CE | −50 units, lot 50 | −1 × 50 | 24000.00 | −1,200,000.00 |
| upstox | HOLDING | SYNBANK BSE | 50 free | 50 × 1 | 1499.00 | 74,950.00 |
| upstox | HOLDING | SYNTECH | 80 free | 80 × 1 | 3200.00 | 256,000.00 |
| upstox | FUTURE | SYN50 Dec | −100 units, lot 50 | −2 × 50 | 24100.00 | −2,410,000.00 |
| upstox | FUTURE | SYN50 Jan | +50 units, lot 50 | 1 × 50 | 24220.00 | 1,211,000.00 |
| dhan | HOLDING | SYNPHAR | 300 free | 300 × 1 | 800.00 | 240,000.00 |
| dhan | OPTION | SYN50 Dec 23500 PE | +2 lots | 2 × 50 | 24000.00 | 2,400,000.00 |
| dhan | FUTURE | SYNBANK Dec | −1 lot | −1 × 400 | 1508.00 | −603,200.00 |

Two brokers report derivatives in units and one in lots; all three end up as lots times
the lot size from the instrument master.

## Gross, netted and net (M3)

**Gross notional** is the sum of the absolute values in the last column:

```
300,000 + 150,000 + 360,000 + 2,410,000 + 1,200,000 + 74,950 + 256,000
  + 2,410,000 + 1,211,000 + 240,000 + 2,400,000 + 603,200 = 11,615,150.00
```

**Gross after contract netting** nets only equivalent contracts:

| Group | Lines | Net | Absolute |
|---|---|---:|---:|
| SYNBANK shares (one ISIN, NSE and BSE) | 300,000 + 150,000 + 74,950 | 524,950.00 | 524,950.00 |
| SYNENRG | | 360,000.00 | 360,000.00 |
| SYNTECH | | 256,000.00 | 256,000.00 |
| SYNPHAR | | 240,000.00 | 240,000.00 |
| SYN50 Dec future | +2,410,000 − 2,410,000 | 0.00 | 0.00 |
| SYN50 Jan future | | 1,211,000.00 | 1,211,000.00 |
| SYNBANK Dec future | | −603,200.00 | 603,200.00 |
| 24500 call | | −1,200,000.00 | 1,200,000.00 |
| 23500 put | | 2,400,000.00 | 2,400,000.00 |
| **Total** | | **3,188,750.00** | **6,795,150.00** |

The December pair is `fully_offset` in the report and still contributes 4,820,000.00 to
gross, which is the difference between 11,615,150.00 and 6,795,150.00. The January
future and the SYNBANK future are not netted against anything. **Net notional** is the
signed total, 3,188,750.00.

## Options and delta exposure (M2, M3)

Time to expiry: 2026-11-27 15:00 IST to 2026-12-29 15:30 IST is 32 days and 30 minutes,
`2,766,600 s ÷ 31,536,000 s = 0.08772831` years (ACT/365).

Implied volatility is solved from each premium at spot 24000.00 and rate 0.065, and
delta is taken from that fit. These values come from the independent reference in
`tests/support/reference.py`:

| Option | Premium | Implied vol | Delta | Delta exposure = units × delta × spot |
|---|---:|---:|---:|---:|
| 24500 call, −50 units | 210.00 | 0.126751 | 0.352505 | −50 × 0.352505 × 24000 = −423,006.00 |
| 23500 put, +100 units | 150.00 | 0.138340 | −0.250325 | 100 × −0.250325 × 24000 = −600,780.00 |

Cash and futures have delta 1, so their delta exposure equals their notional.

| Underlying | Sector | Working | Net delta exposure | Share |
|---|---|---|---:|---:|
| SYNBANK | FINANCIALS | 524,950 − 603,200 | −78,250.00 | 0.069775 |
| SYNENRG | ENERGY | | 360,000.00 | 0.321009 |
| SYNTECH | IT | | 256,000.00 | 0.228273 |
| SYNPHAR | PHARMA | | 240,000.00 | 0.214006 |
| SYN50 | INDEX | 2,410,000 − 2,410,000 + 1,211,000 − 423,006 − 600,780 | 187,214.00 | 0.166937 |
| **Total** | | | **964,964.00** | |

Here the short SYNBANK future does offset the SYNBANK shares, which it did not in the
notional table: delta exposure measures sensitivity, not contract equivalence.

Share is each absolute value over their sum, 1,121,464.00. SYNENRG at 0.321009 exceeds
the configured `max_underlying_share` of 0.30, which is the one limit breach in the
baseline report. ENERGY is also 0.321009 as a sector, under the 0.40 sector limit.

## Uncertainty (M2)

Half the bid-ask spread times units, where a two-sided quote exists:

```
SYNBANK NSE 300 × 0.50 + SYNENRG 150 × 1.00 + Dec future 100 × 1.00 + call 50 × 1.00
  + SYNBANK BSE 50 × 1.00 + SYNTECH 80 × 1.00 + Dec future 100 × 1.00
  + Jan future 50 × 2.00 + put 100 × 1.00 + SYNBANK future 400 × 0.50 = 1,080.00
```

SYNPHAR has only a last price. Its uncertainty is reported as unknown
(`positions_with_unknown_uncertainty: 1`), not as zero.

## Stress (M3)

`SCN-EQ-DOWN-10`: every underlying −10%, implied volatility +0.05.

- Linear positions (everything except the two options) have net notional
  `3,188,750 + 1,200,000 − 2,400,000 = 1,988,750.00`, so their P&L is
  `1,988,750 × −0.10 = −198,875.00`.
- The options are revalued at spot 21,600 and shifted volatility: the short call gains
  10,278.58 and the long puts gain 166,140.56, total 176,419.14 (from the reference).
- Total: `−198,875.00 + 176,419.14 = −22,455.86`.

`SCN-EQ-UP-10`: +10%, implied volatility −0.02. Linear +198,875.00; options −91,535.84
and −14,994.63; total 92,344.53.

`SCN-FIN-DOWN-15`: only the FINANCIALS sector moves, −15%.

```
SYNBANK shares   524,950.00 × −0.15 = −78,742.50
SYNBANK future  −603,200.00 × −0.15 = +90,480.00
total                                  11,737.50
```

## Historical risk (M4)

Net delta exposure by underlying is applied to the last 250 daily returns in
`market/closes_daily.csv` (2025-12-12 to 2026-11-26). With 250 observations the tail
holds 13 days at 95% and 3 days at 99%.

| | Value |
|---|---:|
| Daily volatility of P&L | 9,224.92 |
| 95% one-day VaR / expected shortfall | 15,968.64 / 20,276.24 |
| 99% one-day VaR / expected shortfall | 24,674.29 / 25,958.00 |

These cannot be done by hand; a test recomputes them in plain Python from the CSV. The
history is a seeded random walk, so the figures demonstrate the calculation and nothing
about any real market.

## The degraded scenario (M5)

`risk_report.degraded.json` uses the same book with two faults: the Dhan source reports
itself unavailable, and the SYNENRG quote is from 08:45 UTC, 2,700 seconds before the
valuation time.

| Field | Baseline | Degraded | Why |
|---|---|---|---|
| `completeness.status` | COMPLETE | PARTIAL | Dhan is `MISSING` with `SOURCE_UNAVAILABLE` |
| Gross notional | 11,615,150.00 | 8,371,950.00 | Dhan's 3,243,200.00 is absent, not zero-filled |
| Net delta exposure | 964,964.00 | 1,928,944.00 | Dhan held the short SYNBANK future and the puts |
| SYNENRG price status | FRESH | STALE, 2,700 s | Still valued at 2400.00; flagged, not dropped |
| `freshness.stale_price_gross_notional` | 0.00 | 360,000.00 | |
| Limit summary | 14 OK, 1 BREACH | 0 OK, 2 BREACH, 11 INDETERMINATE | Nothing is `OK` on a partial book |
| Warnings | none | `SOURCE_UNAVAILABLE`, `PRICE_STALE` | |

Without Dhan's puts and short future the book looks more directional than it is:
SYN50 becomes 787,994.00 of 1,928,944.00, a share of 0.408511, breaching both the
underlying and the sector limit. The report says this was evaluated on partial data. The
right reading is "one account is missing", not "the portfolio has become concentrated".
