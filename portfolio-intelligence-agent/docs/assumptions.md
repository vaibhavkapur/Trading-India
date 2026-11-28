# Assumptions, Data Rights & Capability Matrix

**Baseline Date:** 28 November 2026

## 1. Provider References & Verification Status

All broker integrations in this repository are **UNVERIFIED against live broker APIs** during offline development and CI. Public documentation entry points referenced from `../../PLAN.md`:

- Zerodha Kite Connect: https://kite.trade/docs/connect/v3/
- Zerodha Kite MCP (read-only): https://zerodha.com/products/mcp/
- Groww Trading API: https://groww.in/trade-api/docs
- Groww MCP (write tools denied in this repo): https://groww.in/updates/groww-mcp
- Upstox Developer API: https://upstox.com/developer/api-documentation/
- Upstox MCP (read-only): https://upstox.com/developer/api-documentation/mcp-integration/
- DhanHQ Developer Docs: https://dhanhq.co/docs/v2/
- DhanHQ MCP (write tools denied in this repo): https://docs.dhanhq.co/mcp/
- NSE Data Sharing & Usage Policy: https://www.nseindia.in/static/market-data/nse-data-policy

### Dated Capability Matrix (28 November 2026)

| Broker | Official Host | Read Holdings/Positions/Funds | Write Tools | Live API Verification |
|---|---|---|---|---|
| Zerodha | `api.kite.trade` | Planned (consent + subscription required) | Denied | **UNVERIFIED** |
| Groww | `api.groww.in` | Planned (consent + API entitlement required) | Denied at boundary | **UNVERIFIED** |
| Upstox | `api.upstox.com` | Planned (consent + OAuth required) | Denied | **UNVERIFIED** |
| Dhan | `api.dhan.co` | Planned (consent + data entitlement required) | Denied at boundary | **UNVERIFIED** |

## 2. Domain & Financial Assumptions

1. **Synthetic Data Only:** All fixtures use synthetic account aliases (`zr-demo`, `gr-demo`, `ux-demo`, `dh-demo`), synthetic symbols (`SYNBANK`, `SYNTECH`, `SYNENRG`, `SYNPHAR`, `SYNETF5`), and synthetic ISO 6166 check-digit ISINs (`INE901SYN016`, `INE902SYN014`, `INE903SYN012`, `INE904SYN010`, `INF905SYN016`). No real brokerage holdings, PANs, client IDs, or licensed exchange feeds are stored.
2. **ISIN Fungibility & Same-Account Deduplication:** In Indian CDSL/NSDL demat accounts, equity delivery shares are fungible by ISIN across NSE and BSE. Accordingly:
   - Holdings for the same valid ISIN across **different** accounts are merged (summing quantities) while preserving per-account/per-venue lineage and recording cross-account overlap.
   - Multiple rows for the same valid ISIN (or identical `holding_id`) inside the **same** account snapshot are treated as broker export duplicates/cross-exchange mirrors and deduplicated with a `DUPLICATE_HOLDING_ID` warning.
3. **Monetary Precision:** All INR amounts are computed with `decimal.Decimal` quantized to paise (`0.01`, `ROUND_HALF_UP`). Polars is used for analytical sector rollups and cross-checked against exact `Decimal` totals.
4. **Missing Values:** Unknown cost basis (`average_cost_inr=null`) and missing quotes stay `None` (`UNKNOWN`) and are never coerced to `0`.
5. **Capital Separation:** Free equity, pledged equity, available cash, utilized margin, and open F&O notional exposure are reported in distinct buckets; derivatives notional is never added to cash + equity net worth.
6. **Timezones:** All persisted timestamps are timezone-aware UTC; `Asia/Kolkata` (IST) is computed strictly for display.
7. **Reuse Strategy:** Versioned fixture contracts and translators (`translate_cbpr_snapshot`, `translate_mcp_gateway_fixture`) maintain interface compatibility with sibling projects (`cross-broker-portfolio-risk`, `multi-broker-mcp-gateway`, `instrument-master-service`) without requiring a live multi-service cluster to run MVP verification.
8. **Performance Targets:** Observed local latency is recorded by `make report` on the 4-broker synthetic workload (50 iterations). Local p95 target (`< 50 ms`) is derived from fixture measurements and is not a production SLA claim.
