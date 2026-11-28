# Fixtures

Everything here was written for this project. Nothing is real market data, a real
corporate action, a real fee schedule or a real broker record, and the instrument
identifiers and symbols do not belong to any listed company.

| Path | What it is | Used by |
| --- | --- | --- |
| `golden/dataset/` | A seven-session, three-instrument dataset written by hand | `tests/integration/test_golden_fixture.py` |
| `golden/run.json` | The backtest configuration for it | same |
| `golden/expected.json` | The result, worked out by hand below | same |
| `tdi/corporate_actions_sample.json` | Ten records in the corporate-action event format of the Trading-Data-Infrastructure project | `tests/integration/test_pit_and_adapters.py` |

The larger synthetic dataset used by the demo is not stored. It is generated from a seed
by `python -m equity_backtest gen-fixtures`, and the same seed always gives the same
content hash.

## The golden run, by hand

The point of this fixture is that a person can check the simulator's arithmetic with a
calculator. The prices and rates are round on purpose; **the rates are not real charges**.

### Inputs

Calendar: January 2024, sessions Monday to Friday, 26 January a holiday. The run covers
22 January to 31 January: seven sessions (22, 23, 24, 25, 29, 30, 31).

| Instrument | Open and close, 22 and 23 Jan | Later |
| --- | --- | --- |
| `GLD-EQ-0001` | 100.00 | 2-for-1 split effective 29 Jan, then 50.00; closes at 51.00 on 31 Jan |
| `GLD-EQ-0002` | 200.00 | 4.00 dividend, ex-date 24 Jan, paid 30 Jan; trades at 196.00 from 24 Jan |
| `GLD-EQ-0003` | 50.00 | last trades 29 Jan; delisted 30 Jan with a recorded exit price of 40.00 |

Fee schedule (per fill, each component rounded to the paisa, half up): STT 10 bps on both
sides, exchange transaction charge 0.3 bps, SEBI fee 0.01 bps, stamp duty 1.5 bps on buys,
no brokerage, GST 18% on brokerage + exchange charge + SEBI fee.

Configuration: 1,000,000.00 starting cash, `equal_weight_hold` with 90% invested and no
rebalancing, fill at the next session's open, no slippage, no volume cap.

### 22 January: the decision

After the close the strategy sees three instruments and asks for 90% / 3 = 30% of equity
in each: 300,000.00 at the closing prices it can see.

| Instrument | Close | Shares |
| --- | --- | --- |
| `GLD-EQ-0001` | 100.00 | 3,000 |
| `GLD-EQ-0002` | 200.00 | 1,500 |
| `GLD-EQ-0003` | 50.00 | 6,000 |

Nothing fills on the 22nd: the bar the decision was made from cannot fill it. Equity
stays 1,000,000.00.

### 23 January: the fills

Each order fills at the open for a traded value of 300,000.00. Charges on each fill:

| Component | Calculation | Amount |
| --- | --- | --- |
| STT | 300,000 × 0.0010 | 300.00 |
| Exchange charge | 300,000 × 0.00003 | 9.00 |
| SEBI fee | 300,000 × 0.000001 | 0.30 |
| Stamp duty | 300,000 × 0.00015 | 45.00 |
| GST | 18% × (0 + 9.00 + 0.30) = 1.674 | 1.67 |
| **Total** | | **355.97** |

Three fills: 1,067.91 in charges (STT 900.00, exchange 27.00, SEBI 0.90, stamp duty
135.00, GST 5.01).

- Cash: 1,000,000.00 − 900,000.00 − 1,067.91 = **98,932.09**
- Equity: 98,932.09 + 900,000.00 = **998,932.09**

### 24 and 25 January: the dividend

`GLD-EQ-0002` goes ex-dividend. 1,500 shares × 4.00 = 6,000.00 is owed and recorded as a
receivable. The share trades at 196.00, so the holding is worth 294,000.00.

- Equity: 98,932.09 cash + 6,000.00 receivable + 300,000.00 + 294,000.00 + 300,000.00 =
  **998,932.09**. The price fell by the dividend and the dividend is owed: no change.

### 26 to 28 January

Republic Day, then the weekend. No session, no bar, no equity row.

### 29 January: the split

Before the open, 3,000 shares of `GLD-EQ-0001` become 6,000. They trade at 50.00:
300,000.00, as before. Equity is still **998,932.09**. Cost basis is unchanged, so the
split creates no profit or loss.

### 30 January: the delisting and the dividend payment

`GLD-EQ-0003` is delisted with a recorded exit price of 40.00. The 6,000 shares are paid
out at 240,000.00 against a cost of 300,000.00: a realised loss of **60,000.00**. The
position is not dropped and not kept at its last price.

The dividend is paid: 6,000.00 moves from receivable to cash.

- Cash: 98,932.09 + 240,000.00 + 6,000.00 = **344,932.09**
- Equity: 344,932.09 + 300,000.00 + 294,000.00 = **938,932.09**

### 31 January: the end

`GLD-EQ-0001` closes at 51.00: 6,000 × 51.00 = 306,000.00.

- Equity: 344,932.09 + 306,000.00 + 294,000.00 = **944,932.09**

### The result

| Measure | Calculation | Value |
| --- | --- | --- |
| Net P&L | 944,932.09 − 1,000,000.00 | −55,067.91 |
| Realised P&L | the delisting | −60,000.00 |
| Unrealised P&L | +6,000.00 on `0001`, −6,000.00 on `0002` | 0.00 |
| Dividends | | 6,000.00 |
| Charges | | 1,067.91 |
| Check | −60,000.00 + 0.00 + 6,000.00 − 1,067.91 | −55,067.91 |
| Total return | −55,067.91 / 1,000,000.00 | −5.506791% |
| Maximum drawdown | (1,000,000.00 − 938,932.09) / 1,000,000.00 | 6.106791% |
| Benchmark return | 992.00 / 1000.00 − 1 | −0.8% |
| Excess return | −5.506791% − (−0.8%) | −4.706791% |

`expected.json` holds these figures, and the test compares every one of them, session by
session, with what the simulator produces through the same code path as the command
line.

## The Trading-Data-Infrastructure sample

`tdi/corporate_actions_sample.json` follows the record layout of that project's
`CorporateActionEvent` (schema 1.0.0): versioned events with `CORRECTION` and
`CANCELLATION` revisions. The records were written here; none was copied from that
project. They cover what the adapter must do with each kind:

| Record | Expected outcome |
| --- | --- |
| 2-for-1 split | mapped to a `SPLIT` |
| dividend 3.00, then a correction to 4.00 | the correction wins; a tax-withholding warning is raised |
| special dividend, then a cancellation | ignored as `CANCELLED` |
| 1-for-10 reverse split | mapped to a `SPLIT` with ratio 1:10 |
| merger | quarantined: `MISSING_CAPABILITY` |
| symbol change | ignored: `NO_ECONOMIC_EFFECT` |
| dividend in USD | quarantined: `UNSUPPORTED_CURRENCY` |
| split for a security with no mapping | quarantined: `UNKNOWN_SECURITY` |
