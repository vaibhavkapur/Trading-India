# Assumptions, Scope Limits & Source Register

**Baseline Date:** 28 November 2026

## 1. Recorded Engineering Assumptions

1. **Currency & Precision**:
   - All monetary values are modelled in `INR` using exact fixed-point integers scaled by `10^4` (`0.0001 INR`, i.e., 1/100th of a paisa) in Go and `NUMERIC(20,4)` in PostgreSQL.
   - Missing or unreported charges, debits, credits, or running balances are preserved as `OptionalDecimal{Set: false}` (`JSON null` / SQL `NULL`), never coerced to zero.
2. **Timezones & Dates**:
   - All observation, trade execution, ingestion, and review evidence timestamps are persisted in UTC (`RFC3339` / `TIMESTAMPTZ`).
   - Trade dates, settlement due dates, holiday schedules, and `as_of_date` evaluation rules operate in `Asia/Kolkata` (`IST`).
3. **Settlement Calendar (`NSE-BSE-CAL-2026.1`)**:
   - `fixtures/calendars/nse_bse_2026_v1.json` is a **synthetic** versioned calendar covering `2026-01-01` to `2026-12-31` for offline deterministic verification.
   - Includes `EQ` (`T+1` rolling net), `EQT0` (`T+0` optional cycle), `T2T` (`T+1_GROSS` without intraday netting), and `FO` (`T+1` cash).
   - Must be verified against official NSE/BSE clearing corporation holiday circulars before any live read-only use.
4. **Fee Rounding Tolerance**:
   - Default `RECON_FEE_ROUNDING_TOLERANCE=0.0500` INR accounts for Indian statutory charge rounding (e.g., STT integer rupee rounding, GST/SEBI paise rounding across contract notes vs broker trade estimates).
   - Differences within `0 < |diff| <= 0.0500` are **explicitly classified** as `FEE_ROUNDING_DIFF` (`Severity: LOW`) and surfaced in the exception queue rather than silently discarded.
   - Differences exceeding `0.0500` INR are classified as `FEE_MISMATCH` (`Severity: HIGH`).
5. **Broker Integrations & Capability Status**:
   - **Live broker API tests were NOT performed** and are explicitly marked **UNVERIFIED**.
   - Capability matrix (`internal/adapters/capabilities.go`, verified against public docs on 2026-11-28) restricts reconciliation to read-only resources and denies write/order/payout tools (including Groww/Dhan MCP write tools) at the transport boundary.
   - Prerequisite projects (`instrument-master-service`, `trading-tax-cost-engine`, `order-management-system`) are decoupled via versioned fixture contracts (`SchemaVersion = v1.0.0`) so this project runs standalone without a full platform deployment.
6. **External Dependencies**:
   - Go backend uses **zero third-party Go modules** (stdlib only) so offline builds (`GOPROXY=off`) remain deterministic and free of transitive supply-chain risk.
   - Offline React dashboard vendors MIT-licensed `react.js` and `react-dom.js` locally under `web/vendor/` with zero external CDN requests.

## 2. Public Reference Sources (Checked 28 November 2026)

- Zerodha Kite Connect Docs: https://kite.trade/docs/connect/v3/
- Zerodha Kite MCP (read-only): https://zerodha.com/products/mcp/
- Upstox Developer API & Sandbox: https://upstox.com/developer/api-documentation/ and https://upstox.com/developer/api-documentation/sandbox/
- Upstox MCP (read-only): https://upstox.com/developer/api-documentation/mcp-integration/
- Groww Trading API / MCP (write tools denied): https://groww.in/trade-api/docs and https://groww.in/updates/groww-mcp
- DhanHQ Developer Docs / MCP (write tools denied): https://dhanhq.co/docs/v2/ and https://docs.dhanhq.co/mcp/
- NSE Data Sharing & Usage Policy: https://www.nseindia.in/static/market-data/nse-data-policy
- Shared Portfolio Engineering Contract: [Portfolio implementation plan](../../PLAN.md)
