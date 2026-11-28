# Example Reconciliation Walkthrough (Synthetic Indian Cash Equities)

This example traces exact values produced by running `make report` on the synthetic November 2026 Indian market fixtures under `fixtures/`.

## Inputs

| Source Type | File | Records | Notes |
|---|---|---:|---|
| Broker Trades CSV | `fixtures/statements/zerodha_trades_2026-11.csv` | 9 | NSE/BSE EQ + T2T trades across 2026-11-20, 2026-11-23, 2026-11-26 |
| Contract Note (PDF-text) | `fixtures/statements/zerodha_contract_note_2026-11-23.txt` | 6 | 2026-11-23 trades; shifted across Guru Nanak Jayanti (2026-11-24) to 2026-11-25 |
| Contract Note (CSV) | `fixtures/statements/zerodha_contract_note_2026-11-20_26.csv` | 2 | 2026-11-20 (`SBIN`) and 2026-11-26 (`ITC`) |
| Cash Ledger CSV | `fixtures/statements/zerodha_cash_ledger_2026-11.csv` | 3 | Opening balance `500000.0000` INR + settled debits for Nov 20 & Nov 23 notes |
| Settlement Calendar | `fixtures/calendars/nse_bse_2026_v1.json` | 10 holidays | Version `NSE-BSE-CAL-2026.1` (`Asia/Kolkata`) |

## Exact Exception Outcomes (`as_of_date = 2026-11-26`, `fee_tolerance = 0.0500 INR`)

1. **`RELIANCE` (`FEE_ROUNDING_DIFF`, Severity `LOW`)**
   - Trade fees: `193.0800 INR`, Contract note fees: `193.1100 INR`, Variance: `+0.0300 INR` (within `0.0500 INR` tolerance).
   - Explicitly classified rather than silently dropped.
2. **`INFY` (`PARTIAL_MATCH`, Severity `HIGH`)**
   - Trade fill quantity: `100 SHARES` @ `1840.0000 INR` (`184000.0000 INR`).
   - Contract note quantity: `60 SHARES` @ `1840.0000 INR` (`110400.0000 INR`).
   - Variance: `-40 SHARES` (`-73600.0000 INR` gross).
3. **`HDFCBANK` (`FEE_MISMATCH`, Severity `HIGH`)**
   - Trade fees: `95.2000 INR`, Contract note fees: `107.7000 INR`, Variance: `+12.5000 INR` (exceeds `0.0500 INR` tolerance).
4. **`ICICIBANK` (`UNMATCHED_TRADE`, Severity `HIGH`)**
   - Present in broker trades (`BUY 15 @ 1290.0000 = 19350.0000 INR`), missing from contract note (`observed_value = null`).

## Settlement Dates & Pending vs Settled Balances (`as_of_date = 2026-11-26`)

| Symbol | Segment | Trade Date | Nominal Due | Actual Due | Holiday Shifts | Status |
|---|---|---|---:|---:|---|---|
| `SBIN` | `EQ` (`T+1`) | `2026-11-20` | `2026-11-21` | `2026-11-23` | Sat Nov 21, Sun Nov 22 | `SETTLED` |
| `RELIANCE`, `TCS`, `INFY`, `HDFCBANK` | `EQ` (`T+1`) | `2026-11-23` | `2026-11-24` | `2026-11-25` | Tue Nov 24 (Guru Nanak Jayanti) | `SETTLED` |
| `TATAMOTORS` (BUY & SELL) | `T2T` (`T+1_GROSS`) | `2026-11-23` | `2026-11-24` | `2026-11-25` | Tue Nov 24 (unnetted gross obligations) | `SETTLED` |
| `ITC` | `EQ` (`T+1`) | `2026-11-26` | `2026-11-27` | `2026-11-30` | Fri Nov 27 (Clearing Bank Holiday), Sat Nov 28, Sun Nov 29 | `PENDING` |

- **Opening Balance (`2026-11-19`)**: `500000.0000 INR`
- **Settled Debit (`CN-2026-1120-001`, Value `2026-11-23`)**: `-33463.3300 INR`
- **Settled Debit (`CN-2026-1123-001`, Value `2026-11-25`)**: `-222788.5800 INR`
- **Settled Cash Balance (`as_of 2026-11-26`)**: **`243748.0900 INR`**
- **Pending Pay-In (`CN-2026-1126-001`, Due `2026-11-30`)**: **`71358.3600 INR`**
- **Net Projected Cash Balance**: **`172389.7300 INR`**
