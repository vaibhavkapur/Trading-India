# Indian Portfolio Intelligence Agent — Redacted Validation Report

- **Generated (UTC):** `2026-11-28T08:59:07.349949Z`
- **Execution Mode:** `fixture`
- **Live Broker Tests:** UNVERIFIED (offline synthetic fixtures only; no live broker calls performed)
- **All Acceptance Checks Passed:** `True`

## Acceptance Gate Results

| Check | Passed | Key Evidence |
|---|---|---|
| `duplicate_holding_identifiers_do_not_double_count` | `True` | baseline_equity_inr=940000.00, duplicate_scenario_equity_inr=940000.00, deduplicated_gap_count=2 |
| `missing_cost_basis_cannot_become_zero` | `True` | known_cost_basis_inr=703500.00, known_unrealized_pnl_inr=82500.00, missing_cost_basis_isins=['INE902SYN014', 'INE904SYN010'] |
| `cash_and_pledged_holdings_distinguished` | `True` | free_equity_inr=810000.00, pledged_equity_inr=130000.00, available_cash_inr=250000.00, derivatives_gross_notional_inr=1209000.00 |
| `exposure_matches_hand_calculated_fixtures` | `True` | expected_equity_inr=940000.00, observed_equity_inr=940000.00, expected_pnl_inr=104500.00, observed_pnl_inr=104500.00 |
| `unavailable_broker_marked_partial` | `True` | coverage_status=PARTIAL, available_accounts=3, unavailable_accounts=['dhan:dh-demo'] |

## Performance Evidence (Synthetic Workload)

- **Workload:** 4 synthetic brokers (5 ISINs, 8 holdings, 2 NFO derivatives, 4 cash snapshots)
- **Iterations:** 50 (seed: `deterministic-fixture-v1`)
- **Environment:** Python 3.12.15 on macOS-26.5.1-arm64-arm-64bit
- **Latency (ms):** min=1.387, median=2.847, mean=3.467, p95=7.516, max=9.609

---

# Portfolio Intelligence Report — `baseline`

- **Report ID:** `rep:baseline:pia-1dd787bf4c15`
- **Correlation ID:** `pia-1dd787bf4c15`
- **Execution Mode:** `fixture`
- **As-Of (IST):** `2026-11-27T15:00:00+05:30` (UTC: `2026-11-27T09:30:00+00:00`)
- **Coverage:** `COMPLETE` (4/4 accounts)
- **Explanation Grounding Verified:** `True` (`deterministic`)

## Capital Breakdown (Strict Separation)

| Bucket | Value (INR) | Notes |
|---|---:|---|
| Free Equity Holdings | 810000.00 | Unencumbered delivery shares |
| Pledged Equity Holdings | 130000.00 | Collateralized delivery shares |
| **Total Valued Equity** | **940000.00** | Free + Pledged |
| Available Cash | 250000.00 | Distinct from holdings & pledged |
| Utilized Margin | 215000.00 | Broker margin blocked |
| **Cash + Equity Total** | **1190000.00** | Excludes F&O notional |
| Open F&O Gross Notional | 1209000.00 | Separate derivatives bucket |
| Open F&O Net Notional | 1191000.00 | Signed derivatives exposure |

## Consolidated Equity Holdings (Merged by Valid ISIN)

| ISIN | Symbol | Sector | Free | Pledged | Total | Value (INR) | Cost Basis (INR) | P&L (INR) | Accounts |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| `INE901SYN016` | SYNBANK | Financials | 200 | 50 | 250 | 400000.00 | 357500.00 | 42500.00 | dhan:dh-demo, groww:gr-demo, zerodha:zr-demo |
| `INE903SYN012` | SYNENRG | Energy | 60 | 20 | 80 | 200000.00 | 176000.00 | 24000.00 | upstox:ux-demo |
| `INE902SYN014` | SYNTECH | Information Technology | 50 | 0 | 50 | 170000.00 | 156000.00 | 14000.00 | upstox:ux-demo, zerodha:zr-demo |
| `INE904SYN010` | SYNPHAR | Healthcare | 100 | 0 | 100 | 120000.00 | 100000.00 | 20000.00 | groww:gr-demo |
| `INF905SYN016` | SYNETF5 | Broad Market ETF | 200 | 0 | 200 | 50000.00 | 46000.00 | 4000.00 | dhan:dh-demo |

## Holdings Overlap Across Accounts

| ISIN | Symbol | Accounts | Venues | Total Qty | Value (INR) | Split |
|---|---|---:|---|---:|---:|---|
| `INE901SYN016` | SYNBANK | 3 | BSE, NSE | 250 | 400000.00 | dhan:dh-demo: 50, groww:gr-demo: 50, zerodha:zr-demo: 150 |
| `INE902SYN014` | SYNTECH | 2 | BSE, NSE | 50 | 170000.00 | upstox:ux-demo: 10, zerodha:zr-demo: 40 |

## Evidence-Bound Explanation

**Consolidated COMPLETE portfolio across 4/4 accounts: INR 940000.00 equity + INR 250000.00 cash**

- **[CLM-001]** Consolidated view covers 4/4 brokerage accounts with COMPLETE coverage as of 2026-11-27T15:00:00+05:30. _(Evidence: `FACT-COV-001, FACT-COV-002`)_
- **[CLM-002]** Total valued equity holdings are INR 940000.00, comprising INR 810000.00 in free shares and INR 130000.00 in pledged holdings. Available cash across reporting accounts is INR 250000.00 (combined cash + equity: INR 1190000.00). _(Evidence: `FACT-EQ-001, FACT-FREE-001, FACT-PLEDGED-001, FACT-CASH-001, FACT-CASH-002`)_
- **[CLM-003]** Open derivatives consist of 2 contract(s) with gross notional INR 1209000.00 and net notional INR 1191000.00, kept strictly separate from cash equity holdings and cash balances. _(Evidence: `FACT-FO-001, FACT-FO-002, FACT-FO-003`)_
- **[CLM-004]** Holdings overlap detected in 2 security/securities merged by valid ISIN: SYNBANK (INE901SYN016) across 3 accounts (dhan:dh-demo, groww:gr-demo, zerodha:zr-demo); SYNTECH (INE902SYN014) across 2 accounts (upstox:ux-demo, zerodha:zr-demo). _(Evidence: `FACT-OVLP-001, FACT-OVLP-ITEM-01, FACT-OVLP-ITEM-02`)_
- **[CLM-005]** Largest single-stock exposure is SYNBANK (INE901SYN016) at 42.5532% of valued equity; equity HHI is 2781.80; largest sector is Financials at 42.5532% (INR 400000.00). _(Evidence: `FACT-CONC-001, FACT-CONC-002, FACT-SEC-001`)_
- **[CLM-006]** Unrealized P&L across all valued holdings is INR 104500.00 (12.5075%) on cost basis INR 835500.00 covering 100.0000% of valued equity. _(Evidence: `FACT-PNL-001, FACT-PNL-002, FACT-PNL-003, FACT-PNL-004, FACT-PNL-005`)_

## Explicit Data Gaps & Diagnostics

_No data gaps detected._

> Read-only informational summary computed strictly from normalized snapshots and market quotes. Not investment advice, portfolio management, or a trade recommendation.


---

# Portfolio Intelligence Report — `unavailable_broker`

- **Report ID:** `rep:unavailable_broker:pia-6a12cf60a964`
- **Correlation ID:** `pia-6a12cf60a964`
- **Execution Mode:** `fixture`
- **As-Of (IST):** `2026-11-27T15:00:00+05:30` (UTC: `2026-11-27T09:30:00+00:00`)
- **Coverage:** `PARTIAL` (3/4 accounts)
- **Explanation Grounding Verified:** `True` (`deterministic`)

## Capital Breakdown (Strict Separation)

| Bucket | Value (INR) | Notes |
|---|---:|---|
| Free Equity Holdings | 680000.00 | Unencumbered delivery shares |
| Pledged Equity Holdings | 130000.00 | Collateralized delivery shares |
| **Total Valued Equity** | **810000.00** | Free + Pledged |
| Available Cash | 200000.00 | Distinct from holdings & pledged |
| Utilized Margin | 155000.00 | Broker margin blocked |
| **Cash + Equity Total** | **1010000.00** | Excludes F&O notional |
| Open F&O Gross Notional | 1200000.00 | Separate derivatives bucket |
| Open F&O Net Notional | 1200000.00 | Signed derivatives exposure |

## Consolidated Equity Holdings (Merged by Valid ISIN)

| ISIN | Symbol | Sector | Free | Pledged | Total | Value (INR) | Cost Basis (INR) | P&L (INR) | Accounts |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| `INE901SYN016` | SYNBANK | Financials | 150 | 50 | 200 | 320000.00 | 285000.00 | 35000.00 | groww:gr-demo, zerodha:zr-demo |
| `INE903SYN012` | SYNENRG | Energy | 60 | 20 | 80 | 200000.00 | 176000.00 | 24000.00 | upstox:ux-demo |
| `INE902SYN014` | SYNTECH | Information Technology | 50 | 0 | 50 | 170000.00 | 156000.00 | 14000.00 | upstox:ux-demo, zerodha:zr-demo |
| `INE904SYN010` | SYNPHAR | Healthcare | 100 | 0 | 100 | 120000.00 | 100000.00 | 20000.00 | groww:gr-demo |

## Holdings Overlap Across Accounts

| ISIN | Symbol | Accounts | Venues | Total Qty | Value (INR) | Split |
|---|---|---:|---|---:|---:|---|
| `INE901SYN016` | SYNBANK | 2 | BSE, NSE | 200 | 320000.00 | groww:gr-demo: 50, zerodha:zr-demo: 150 |
| `INE902SYN014` | SYNTECH | 2 | BSE, NSE | 50 | 170000.00 | upstox:ux-demo: 10, zerodha:zr-demo: 40 |

## Evidence-Bound Explanation

**Consolidated PARTIAL portfolio across 3/4 accounts: INR 810000.00 equity + INR 200000.00 cash**

- **[CLM-001]** Consolidated view is PARTIAL: 3/4 brokerage accounts are available (unavailable: dhan:dh-demo). _(Evidence: `FACT-COV-001, FACT-COV-002`)_
- **[CLM-002]** Total valued equity holdings are INR 810000.00, comprising INR 680000.00 in free shares and INR 130000.00 in pledged holdings. Available cash across reporting accounts is INR 200000.00 (combined cash + equity: INR 1010000.00). _(Evidence: `FACT-EQ-001, FACT-FREE-001, FACT-PLEDGED-001, FACT-CASH-001, FACT-CASH-002`)_
- **[CLM-003]** Open derivatives consist of 1 contract(s) with gross notional INR 1200000.00 and net notional INR 1200000.00, kept strictly separate from cash equity holdings and cash balances. _(Evidence: `FACT-FO-001, FACT-FO-002, FACT-FO-003`)_
- **[CLM-004]** Holdings overlap detected in 2 security/securities merged by valid ISIN: SYNBANK (INE901SYN016) across 2 accounts (groww:gr-demo, zerodha:zr-demo); SYNTECH (INE902SYN014) across 2 accounts (upstox:ux-demo, zerodha:zr-demo). _(Evidence: `FACT-OVLP-001, FACT-OVLP-ITEM-01, FACT-OVLP-ITEM-02`)_
- **[CLM-005]** Largest single-stock exposure is SYNBANK (INE901SYN016) at 39.5062% of valued equity; equity HHI is 2830.37; largest sector is Financials at 39.5062% (INR 320000.00). _(Evidence: `FACT-CONC-001, FACT-CONC-002, FACT-SEC-001`)_
- **[CLM-006]** Unrealized P&L across all valued holdings is INR 93000.00 (12.9707%) on cost basis INR 717000.00 covering 100.0000% of valued equity. _(Evidence: `FACT-PNL-001, FACT-PNL-002, FACT-PNL-003, FACT-PNL-004, FACT-PNL-005`)_

## Explicit Data Gaps & Diagnostics

- **[BROKER_UNAVAILABLE / CRITICAL]** `dhan:dh-demo`: Account dhan:dh-demo is unavailable (Synthetic timeout while querying DhanHQ read-only holdings endpoint.). _Impact: Portfolio totals, overlap, and concentration reflect partial coverage and exclude this account._

> Read-only informational summary computed strictly from normalized snapshots and market quotes. Not investment advice, portfolio management, or a trade recommendation.
