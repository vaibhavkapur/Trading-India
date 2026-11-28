# Assumptions, Source Register & Verification Status

> **Disclaimer:** This repository is a policy-as-code engineering prototype for educational and architectural evaluation. It is **not** regulatory certification, legal advice, or broker/exchange approval.

## 1. Source References Recorded (Checked 28 November 2026)

| Source ID | Authority / Broker | Reference URL | Verification Status |
|---|---|---|---|
| `SEBI-CIR-2025-02-04` | SEBI | https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html | Documented reference; exact clause mapping must be reviewed by compliance counsel before non-prototype use |
| `SEBI-CIR-2025-09-30` | SEBI | https://www.sebi.gov.in/legal/circulars/sep-2025/extension-of-timeline-for-implementation-of-sebi-circular-dated-february-04-2025-on-safer-participation-of-retail-investors-in-algorithmic-trading-_96979.html | Documented reference |
| `NSE-ALGO-FRAMEWORK-2025` | NSE | https://www.nseindia.com/static/trade/platform-services-non-neat-decision-support-tools-algorithm-trading | Documented reference |
| `BSE-ALGO-FRAMEWORK-2025` | BSE | https://www.bseindia.com/markets/MarketInfo/NoticesCirculars.aspx | Synthetic placeholder reference — exact BSE circular number must be verified before non-fixture use |
| `BROKER-ZERODHA-KITE-V3` | Zerodha | https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip | Live API tests **unverified** (offline fixtures only) |
| `BROKER-UPSTOX-API-V2` | Upstox | https://upstox.com/developer/api-documentation/sandbox/ | Live/sandbox network tests **unverified** (offline mock used in CI) |
| `BROKER-GROWW-TRADE-API` | Groww | https://groww.in/trade-api/docs | Live API tests **unverified**; Groww MCP write tools explicitly denied |
| `BROKER-DHAN-HQ-V2` | Dhan | https://dhanhq.co/docs/v2/authentication/ | Live API tests **unverified**; DhanHQ MCP write tools explicitly denied |

## 2. Modeled Policy Assumptions (Synthetic Fixtures)

1. **Retail OPS Threshold:** Modeled as `10 ops/sec` per account and `10 ops/sec` cross-broker aggregate per `investor_entity_id`, shared across `place`, `modify`, and `cancel`, with `require_algo_reg_above_ops=8` for `api_retail` in `sebi-retail-algo-v1.json`. Exact exchange/broker OPS thresholds and grace rules must be re-verified against live circulars before any real deployment.
2. **Algo Registration & Categories:** `white_box`, `black_box`, and `unknown` require `algo_registration_id` evidence; `api_retail` is permitted below `require_algo_reg_above_ops` and fails closed above it.
3. **Static IP & Daily Auth:** Required and verified (`TriTrue`). Unknown values (`TriUnknown` or `nil` `expires_at`) fail closed.
4. **Segments & Universe:** NSE/BSE `CASH` equities are modeled first, plus one synthetic index options universe (`NSE:FIXINDEX` `OPT`). Groww is modeled as `CASH`-only in the fixture capability matrix to verify explicit `ERR_UNSUPPORTED_CAPABILITY` handling.
5. **Broker Sandboxes:** Only Upstox has a documented public order sandbox (`api-sandbox.upstox.com`). Zerodha, Groww, and Dhan fail closed with `ERR_SANDBOX_UNSUPPORTED` in `sandbox` mode.
6. **Timezones & Money:** Persisted timestamps use UTC; presentation and exchange session windows use `Asia/Kolkata` (`IST`, UTC+05:30). All monetary values use exact fixed-point integer `Paise` (`int64`).
7. **Storage:** Offline local runs and CI use atomic file-backed JSON/JSONL persistence in `.local-state/`. A PostgreSQL schema (`migrations/001_init.sql`) is provided for future multi-instance deployment; live PostgreSQL integration tests are **unverified** in this offline environment.
8. **Performance Baseline:** Latency and throughput figures emitted by `make report` reflect the local offline in-memory fixture workload only and are **not** production SLAs.
