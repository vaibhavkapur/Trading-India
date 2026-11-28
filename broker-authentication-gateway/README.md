# Broker authentication gateway

A local Go service that holds broker sessions for your own accounts. You log in on the broker's own site; the gateway validates the callback, encrypts the token into a local vault, and gives each adapter a scoped handle instead of the token. It tracks expiry, revokes on request, checks account capabilities with read-only calls, and keeps a redacted audit trail.

It supports Zerodha Kite Connect, Upstox, DhanHQ and Groww.

**Status.** Everything described under "Implemented" below runs and is tested offline against a synthetic broker built from the brokers' public documentation. **Nothing has been run against a live broker or a real account.** The default mode is `fixture` and needs no credentials or network.

## Quickstart

Needs Go 1.24 or later. The core module uses only the standard library, so nothing is downloaded.

```bash
make setup      # check the toolchain and build
make demo       # 22-step offline demo, 12 of them failure cases
make test       # every test, with the race detector
make report     # tests + benchmarks + lint -> reports/validation-report.{json,md}
```

Other targets: `make demo-http` drives the same flow through a real loopback listener with curl, `make example` runs a small adapter that uses a scoped handle, `make lint`, `make integration-test`, and `make help` for the rest.

To try it by hand in fixture mode:

```bash
make build
export AUTHGW_ADMIN_TOKEN="$(openssl rand -hex 24)"         # at least 32 characters
bin/authgateway account-add --broker upstox --label main    # prints the account ID and a login_url
bin/authgateway serve
```

Open the `login_url` in a browser. The "broker" page you land on is the synthetic one the gateway serves itself at `/fixture-broker/`. Approve, and the callback stores a token. Then, from a second terminal with the same `AUTHGW_ADMIN_TOKEN`:

```bash
A=acct_...   # the ID account-add printed
api() { curl -s -H "Authorization: Bearer $AUTHGW_ADMIN_TOKEN" "$@"; }
api http://127.0.0.1:8787/v1/accounts/$A/token                           # expiry, scopes, mode; never the token
api -X POST http://127.0.0.1:8787/v1/accounts/$A/capabilities/refresh    # read-only probes
api -X POST http://127.0.0.1:8787/v1/accounts/$A/handles -d '{"consumer":"reader","scopes":["profile.read"]}'
api -X POST http://127.0.0.1:8787/v1/accounts/$A/revoke -d '{"reason":"done"}'
api http://127.0.0.1:8787/v1/audit
```

Every admin endpoint has a CLI equivalent (`bin/authgateway help`). The CLI opens the data directory itself, so stop `serve` before using it. In fixture mode the synthetic broker lives in the `serve` process, so tokens it issued are rejected after a restart and the account shows `reauthorization_required`; log in again. See the [runbook](docs/runbook.md#fixture-mode-after-a-restart).

## How it works

```mermaid
flowchart LR
    U[You, in a browser] -->|1. start login| G[Gateway]
    G -->|2. redirect with state| B[Broker login page]
    B -->|3. you log in and consent| B
    B -->|4. callback: code + state| G
    G -->|5. exchange code| B
    G -->|6. seal token| V[(Encrypted vault<br/>one per mode)]
    G -->|7. metadata, audit| S[(Metadata store<br/>file or PostgreSQL)]
    A[Adapter] -->|8. request + handle| G
    G -->|9. decide, sign, forward| B
```

The plan's chain is `User consent → broker auth flow → backend callback → secret vault → scoped token handle → adapter`. Steps 1 to 4 are the consent and callback, 5 to 7 the vault, 8 and 9 the handle.

An adapter never holds a token. It calls `gateway.Client(handleID, AccessRequest{Mode, Consumer})` and gets an `http.Client`. For every request the gateway checks, in order: the handle is active and belongs to this consumer and mode, the token is active and unexpired, the host is on the broker's allowlist for this mode, the endpoint is one the gateway can classify, and the handle holds the scope that endpoint needs. Only then does it decrypt the token, strip any credential the adapter set, sign the request and send it. Anything it cannot classify is refused.

## Implemented

| Plan milestone | What exists | Where |
|---|---|---|
| M1 Broker flows and prerequisites | Each broker's documented flows, prerequisites, expiry rules, sandbox scope and static-IP rules, with sources. Flows that need an OTP, PIN or TOTP are listed and deliberately not implemented. | [`docs/broker-matrix.md`](docs/broker-matrix.md), generated from the connectors |
| M2 Connectors, callback validation, secret store | Four connectors. Redirect login (Upstox, Zerodha, Dhan), key-approval login (Groww), token import from stdin (Upstox, Dhan, Groww). Single-use `state`, a browser-bound nonce cookie, and constant-time comparison. AES-256-GCM vault per mode. | `internal/broker`, `internal/service/login.go`, `internal/vault` |
| M3 Expiry, revocation, reauthorization | Expiry from the broker's response, the token's own claim or the documented daily cut-off, whichever is earliest. Expired secrets are purged. Revocation ends the token, the secret and every handle. Reauthorizing is a new login by you; handles suspended by expiry work again, revoked ones do not. | `internal/service/access.go`, `lifecycle.go` |
| M4 Capability checks and static-IP evidence | Read-only probes into versioned `CapabilitySnapshot`s that go stale after 12 hours. Static-IP evidence is read where the broker has a read API (Dhan) and otherwise recorded as your attestation. Nothing at the broker is ever changed. | `internal/service/capability.go` |
| M5 Health and redacted audit | `/healthz`, `/v1/health`, Prometheus-format `/metrics`, an append-only audit trail with an allowlist of detail keys, correlation IDs with no account data, and a log handler that scrubs every known secret. | `internal/service/health.go`, `metrics.go`, `internal/redact` |

Also implemented: a CLI and a loopback HTTP API, an optional PostgreSQL metadata store, a project secret scanner, and the validation report.

### Modes

One gateway process serves exactly one mode. Each mode has its own data directory, vault, vault key derivation and host allowlist, and a token, handle or vault record from one mode is refused in another.

| `TRADING_MODE` | Talks to | Needs | Scopes available |
|---|---|---|---|
| `fixture` (default) | Built-in synthetic broker, in memory | Nothing | All, including `orders.write` against the synthetic broker |
| `paper` | Same synthetic broker, separate data | Nothing | Same as fixture |
| `sandbox` | `api-sandbox.upstox.com` only | `AUTHGW_SANDBOX_ENABLED=true`, a vault key, a sandbox token you generate in the Upstox console | `orders.write` only (place, modify, cancel) |
| `live_read_only` | Each broker's production API | `AUTHGW_LIVE_READ_ONLY_CONSENT=read-only-access-to-my-own-accounts`, a vault key, your own broker app credentials | Read scopes only. No handle can hold `orders.write`, and no write is forwarded |

There is no live execution mode. Only Upstox documents a sandbox; the other three brokers have no sandbox mode here.

### Contracts

`contract/` is the published surface for downstream projects: `BrokerAccountRef`, `TokenMetadata`, `AuthSession`, `ScopedHandle`, `CapabilitySnapshot`, `AuditEvent` and `HealthReport`, each with a schema version (for example `bag.token_metadata/v1`), validation, and golden JSON files in [`fixtures/contracts/`](fixtures/contracts/). Unknown values are explicit: an unknown capability is `"unknown"` and an unknown expiry is `null`, and both are refused rather than read as yes or zero.

Error codes are stable strings: `INVALID_INPUT`, `INVALID_STATE`, `NONCE_MISMATCH`, `SESSION_REPLAYED`, `AUTH_REQUIRED`, `AUTH_EXPIRED`, `AUTH_REVOKED`, `EXPIRY_UNKNOWN`, `MODE_MISMATCH`, `SCOPE_DENIED`, `WRITE_BLOCKED`, `HOST_NOT_ALLOWED`, `PERMISSION_DENIED`, `UNSUPPORTED_CAPABILITY`, `STALE_INPUT`, `SOURCE_UNAVAILABLE`, `CONFIG_INVALID` and a few more in [`contract/errors.go`](contract/errors.go).

## Scope limits

- No production trading. `live_read_only` cannot place, modify or cancel an order.
- No funds transfer, withdrawal or payout endpoint is classified, so any such request is refused.
- No automation of password, PIN, OTP or TOTP entry. The brokers' TOTP token endpoints are documented in the matrix and not implemented.
- No change to broker settings. Dhan's `setIP` and `modifyIP` are refused whatever scopes a handle holds.
- Single user, loopback only. The listener refuses non-loopback addresses and unexpected `Host` headers.
- No real holdings, account identifiers or licensed data in the repository. Fixtures are synthetic.

## Implemented, unverified and planned

**Verified offline** (see [`reports/validation-report.md`](reports/validation-report.md)): the five required scenarios, the rest of the test suite, the demo, and the HTTP walkthrough. The optional PostgreSQL store passed its suite against a local PostgreSQL 16; that run is opt-in and the report says whether it was included.

**Not verified:**

- Any flow against a live broker or real account. The connectors' wire formats come from documentation.
- `sandbox` and `live_read_only` have only been exercised against a stub transport.
- Dhan's profile and static-IP response field names, and whether Upstox and Groww require a static IP.
- `staticcheck`, `golangci-lint`, `govulncheck` and `gitleaks` run only if installed. They were not installed where the report was generated, and it lists them as skipped.
- The CI workflow has not been executed on GitHub.

**Planned, not implemented:**

- OS keychain as a vault key source, and a permission-review dashboard (the plan's stretch goal).
- Request forwarding for adapters in another process. Today an adapter must be a Go program that embeds the `gateway` package; over HTTP it can only ask for a decision (`POST /v1/handles/{id}/check`).
- An opt-in smoke test against a real broker.
- Dhan's token renewal and Upstox's notifier-webhook token request.

## Layout

```text
contract/            Published contracts, schema versions, error codes
gateway/             Public Go API: Open, Client, Handler; the scenario and integration tests
internal/broker/     Connectors, host allowlist, endpoint classification, rate limiter
internal/service/    Login, access decisions, lifecycle, capabilities, health, metrics, audit
internal/vault/      AES-256-GCM secret store
internal/store/      Metadata store: file (default) and SQL; shared conformance suite
internal/redact/     Secret type, scrubbing registry, redacting log handler
internal/fixturebroker/  The synthetic broker used by offline modes, tests and the demo
internal/httpapi/    Loopback HTTP API
internal/cli/        Commands behind cmd/authgateway
internal/secretscan/ Project secret scanner (cmd/secretscan)
postgres/            Separate module: pgx driver, authgateway-pg binary, opt-in tests
fixtures/            Synthetic broker data and golden contract files
examples/            A consumer adapter and a curl walkthrough
scripts/             lint, report and PostgreSQL test scripts
docs/                architecture, runbook, assumptions, broker matrix
reports/             Validation report and demo transcript from the last `make report`
```

## More

- [`docs/architecture.md`](docs/architecture.md): components, the decision path, storage, threat model.
- [`docs/runbook.md`](docs/runbook.md): configuration per mode, reset, diagnosis, deletion, recovery, PostgreSQL.
- [`docs/assumptions.md`](docs/assumptions.md): what was checked against which source, and what was not.
- [`plan.md`](plan.md): the plan this implements, with its checklist.
