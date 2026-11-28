# Indian Trading Terminal

**Project:** 06/30 · `trading-india/trading-terminal`  
**Mode default:** `TRADING_MODE=fixture` (100% offline synthetic fixtures; no live broker execution)  
**Stack:** Go (BFF, domain engine, RFC 6455 WebSocket, PostgreSQL SQL store), React 18 (local UMD bundle), TypeScript contracts

A unified, account-isolated trading terminal for linked-account holdings, normalized NSE/BSE market watch, exchange session & quote freshness tracking, two-step immutable paper order previews, and a paper/sandbox order blotter with append-only audit history.

## Architecture

```text
Browser (React 18 + TS contracts)
  │  Cookie / Bearer auth + WebSocket (/api/v1/ws)
  ▼
Authenticated BFF (Go net/http + RFC 6455 WS Hub + CSP + Rate Limit)
  │
  ├──▶ Market Data Adapter (v1 synthetic fixtures → freshness + IST session)
  ├──▶ Portfolio Adapter   (strict account_id isolation guard)
  ├──▶ Risk Preview Engine (exact int64 paise tick/lot/product/circuit/charges/margin)
  ├──▶ Approval Seal       (HMAC-SHA256 immutable ApprovalReceipt)
  └──▶ Paper / Sandbox OMS (fixture/paper + opt-in Upstox sandbox; live writes blocked)
         │
         ▼
      Store (Memory / JSONL WAL FileStore / PostgreSQL SQL Store)
```

## Quickstart (Offline, Zero External Credentials)

```bash
cd trading-terminal
make setup
make demo          # Run synthetic Indian-market demo + all 5 required verification scenarios
make report        # Export machine-readable validation & benchmark report to build/report.json
make test          # Run unit, contract, and UI/a11y tests
make integration-test # Run HTTP/WebSocket integration and acceptance scenario tests
make lint          # Run gofmt, go vet, and node --check
make security      # Run offline dependency, advisory, and secret scan
make ci            # Run the complete offline CI pipeline
```

### Launch the interactive web terminal locally

```bash
cp .env.example .env  # optional; defaults work directly
make serve
# Open http://127.0.0.1:8086 and authenticate with TERMINAL_AUTH_TOKEN (default: local-dev-session-token)
```

## Supported Features (Implemented vs Planned)

| Area | Status | Notes |
|---|---|---|
| Broker/account selector & dated capability matrix | **Implemented** | Synthetic accounts for Zerodha, Upstox, Groww, DhanHQ with strict `account_id` isolation |
| Normalized NSE/BSE cash equity watchlist & portfolio | **Implemented** | Preserves `as_of`, `ingested_at`, `provenance`, and `null` unknown values |
| Live freshness labels (`FRESH`/`DELAYED`/`STALE`/`UNKNOWN`) & IST session state | **Implemented** | Stale/unknown quotes visibly flagged and disable price-dependent paper actions |
| WebSocket streaming & snapshot restoration on reconnect | **Implemented** | Pure-Go RFC 6455 WS server & client; full snapshot restored on reconnect |
| Paper order ticket with tick/lot/product/circuit/cost/margin preview | **Implemented** | Exact fixed-point `int64` paise arithmetic; effective-dated Indian fee schedule |
| Cryptographically sealed immutable `ApprovalReceipt` | **Implemented** | HMAC-SHA256 seal + canonical ticket hash; any post-approval mutation fails closed (`PREVIEW_TERMS_MUTATED`) |
| Paper & Upstox-sandbox-only order blotter + cancel + audit trail | **Implemented** | Live writes permanently fail closed (`LIVE_WRITE_UNAVAILABLE`) |
| Durable persistence (JSONL WAL + PostgreSQL DDL & SQL store) | **Implemented** | Restart persistence verified offline; PostgreSQL SQL contract tested with in-process SQL driver |
| Downloadable synthetic session report | **Implemented** | `GET /api/v1/reports/session?account_id=...` |
| Live broker API integration & live execution | **Not implemented / Out of scope** | Explicitly prohibited by portfolio engineering contract; live broker tests are **unverified** |
| Multi-leg F&O payoff visualization | **Planned (Stretch)** | Cash equities (NSE/BSE) covered first per MVP boundary |

## Scope Limits & Safety Guarantees

- **No production trading or funds transfers:** `TRADING_MODE=live` and `live_read_only` writes fail closed at config, preview, approval, and submission boundaries (`LIVE_WRITE_UNAVAILABLE`).
- **No unverified broker sandboxes:** Only Upstox has a documented sandbox endpoint (`api-sandbox.upstox.com`), gated behind `UPSTOX_SANDBOX_ENABLED=true` and an explicit host allowlist (production hosts `api.upstox.com` / `api-hft.upstox.com` are permanently blocked). Zerodha, Groww, and DhanHQ return `UNSUPPORTED_CAPABILITY` for sandbox mode.
- **No real account data or secrets:** All fixtures under [fixtures/v1/](fixtures/v1/accounts.json) are synthetic.

## Documentation & Examples

- [Architecture](docs/architecture.md)
- [Operations Runbook](docs/runbook.md)
- [Assumptions & Verification Register](docs/assumptions.md)
- [Example Order Preview & Approval Walkthrough](examples/paper_order_walkthrough.json)
