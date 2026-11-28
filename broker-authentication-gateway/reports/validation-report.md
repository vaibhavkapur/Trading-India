# Validation report: broker authentication gateway

Generated 2026-11-28T10:03:14Z by `make report`. Machine-readable copy: `validation-report.json` (schema `bag.validation_report/v1`).

**Overall: pass.** All required scenarios, tests, checks that were installed, and demo steps passed offline. Skipped checks are listed; nothing was verified against a live broker. The optional PostgreSQL store's tests also passed against a local PostgreSQL server.

Everything below was observed offline against the synthetic fixture broker. Nothing was verified against a live broker or a real account. Broker documentation was last read on 2026-11-28.

## Required scenarios

| Scenario | Result | Subtests | Test |
|---|---|---|---|
| Invalid OAuth state rejected | pass | 10 | `TestScenario_InvalidOAuthStateRejected` |
| Expired token blocks calls | pass | 7 | `TestScenario_ExpiredTokenBlocksCalls` |
| Tokens never appear in logs or Git | pass | 0 | `TestScenario_TokensNeverAppearInLogsOrStorage` |
| Tokens never appear in logs or Git (repository half) | pass | 0 | `TestScenario_RepositoryHoldsNoSecrets` |
| Sandbox token cannot authenticate live requests | pass | 11 | `TestScenario_SandboxTokenCannotAuthenticateLive` |
| Revocation disables dependent access | pass | 10 | `TestScenario_RevocationDisablesDependentAccess` |

## Tests

`go test -race -count=1 -json ./...`: 427 passed, 0 failed, 0 skipped (counts include subtests).

| Package | Result | Passed | Failed | Skipped |
|---|---|---|---|---|
| `broker-authentication-gateway/cmd/authgateway` | no test files | 0 | 0 | 0 |
| `broker-authentication-gateway/cmd/secretscan` | no test files | 0 | 0 | 0 |
| `broker-authentication-gateway/contract` | pass | 80 | 0 | 0 |
| `broker-authentication-gateway/examples/adapter` | pass | 1 | 0 | 0 |
| `broker-authentication-gateway/fixtures` | no test files | 0 | 0 | 0 |
| `broker-authentication-gateway/gateway` | pass | 83 | 0 | 0 |
| `broker-authentication-gateway/internal/broker` | pass | 90 | 0 | 0 |
| `broker-authentication-gateway/internal/cli` | pass | 10 | 0 | 0 |
| `broker-authentication-gateway/internal/config` | pass | 30 | 0 | 0 |
| `broker-authentication-gateway/internal/demo` | pass | 1 | 0 | 0 |
| `broker-authentication-gateway/internal/detrand` | no test files | 0 | 0 | 0 |
| `broker-authentication-gateway/internal/fixturebroker` | no test files | 0 | 0 | 0 |
| `broker-authentication-gateway/internal/httpapi` | pass | 32 | 0 | 0 |
| `broker-authentication-gateway/internal/redact` | pass | 10 | 0 | 0 |
| `broker-authentication-gateway/internal/report` | pass | 16 | 0 | 0 |
| `broker-authentication-gateway/internal/secretscan` | pass | 13 | 0 | 0 |
| `broker-authentication-gateway/internal/service` | no test files | 0 | 0 | 0 |
| `broker-authentication-gateway/internal/store` | pass | 27 | 0 | 0 |
| `broker-authentication-gateway/internal/store/storetest` | no test files | 0 | 0 | 0 |
| `broker-authentication-gateway/internal/vault` | pass | 34 | 0 | 0 |

## Lint and scans

| Check | Result | Detail |
|---|---|---|
| gofmt | pass | all Go files formatted |
| go-vet | pass | go vet ./... (core module) |
| go-vet-postgres | pass | go vet ./... (postgres module) |
| staticcheck | skipped | not installed; this check did not run |
| golangci-lint | skipped | not installed; this check did not run |
| core-dependencies | pass | the core module requires no third-party modules (standard library only) |
| go-mod-verify | pass | go mod verify (core module) |
| govulncheck | skipped | not installed; this check did not run. The core module has no third-party dependencies; the postgres module's (pgx) are unscanned |
| secretscan | pass | project secret scan: no credential-shaped strings or runtime secret files, .gitignore covers runtime data |
| gitleaks | skipped | not installed; this check did not run |
| env-file | pass | no .env file in the project directory |
| generated-files | pass | docs/broker-matrix.md and .env.example match their generators |

## Performance evidence

| Benchmark | Iterations | ns/op | B/op | allocs/op |
|---|---|---|---|---|
| `BenchmarkAccessDecision` | 200 | 8914 | 21586 | 48 |
| `BenchmarkAccessDenied` | 200 | 7534 | 21525 | 52 |
| `BenchmarkConsumerRoundTrip` | 200 | 27919 | 50642 | 161 |
| `BenchmarkLoginRoundTrip` | 200 | 27026265 | 2395718 | 1641 |
| `BenchmarkVaultGet` | 200 | 518 | 160 | 4 |
| `BenchmarkVaultPut` | 200 | 4030244 | 6071 | 32 |

- Command: `go test -run '^$' -bench . -benchmem -benchtime 200x ./gateway/ ./internal/vault/`
- Workload: One fixture-mode gateway with one account, one active token and one handle, on the file store and the encrypted file vault, against the in-memory synthetic broker. AccessDecision is one permitted decision (handle lookup, consumer and mode match, token status and expiry, host allowlist, endpoint classification, scope check, vault decryption of the credential); nothing is sent. AccessDenied is a request outside the handle's scopes, refused before decryption and audited. ConsumerRoundTrip adds request signing and the in-memory broker's response. LoginRoundTrip is a whole redirect login (start, consent, callback, token exchange, fsynced vault and metadata writes); each iteration adds one superseded token record to the state file. VaultGet opens and VaultPut seals one 39-byte payload with AES-256-GCM in a vault holding 8 records; Put includes the atomic, fsynced rewrite of the vault file.
- Seed: Fixture data seed bag-fixture-seed-20261128; fixed fixture clock starting 2026-11-30T04:00:00Z.
- Baseline: None. This is the first measurement; there is no earlier version to compare against and no target was set in plan.md.
- Units: ns_per_op is wall-clock nanoseconds per operation; bytes_per_op and allocs_per_op are heap bytes and allocations per operation, as reported by `go test -bench -benchmem`.
- Environment: go1.27.1, darwin/arm64, 10 CPUs, Apple M5
- Caveat: Single short run on a developer machine with an in-memory broker. The numbers show the gateway's own overhead only; real broker latency is network-bound and far larger. Do not read them as throughput claims.

## PostgreSQL store (optional)

Status: **verified**. The store conformance suite, restart, concurrent migration, mode separation and an end-to-end gateway run passed against a real local PostgreSQL server. No hosted or production database was used.

`AUTHGW_TEST_EMBEDDED_POSTGRES=1 go test -count=1 -json ./... (in postgres/)`: 16 passed, 0 failed, 0 skipped.

## Demo

22 steps, 12 of them failure cases; all matched: true. Full transcript: `demo-transcript.txt`.

| # | Kind | Step | Observed | Match |
|---|---|---|---|---|
| 1 | normal | User-driven zerodha authorization | active, expires 2026-12-01 06:00 IST (documented_policy) | true |
| 2 | normal | User-driven upstox authorization | active, expires 2026-12-01 03:30 IST (documented_policy) | true |
| 3 | normal | User-driven groww authorization | active, expires 2026-12-01 06:00 IST (broker_response) | true |
| 4 | normal | User-driven dhan authorization | active, expires 2026-12-01 09:30 IST (broker_response) | true |
| 5 | normal | Adapter reads the Upstox profile through a scoped handle; it never sees the token | forwarded, broker answered HTTP 200 | true |
| 6 | normal | Read-only capability check and static-IP evidence for Dhan | source=fixture partial=false segment.DERIVATIVE=supported data.api=not_entitled static_ip=yes via broker_api_read (203.0.x.x) | true |
| 7 | normal | Static-IP evidence for Zerodha is recorded as a user attestation | static_ip=yes via user_attestation (198.51.x.x), requirement=required_for_order_apis | true |
| 8 | failure | Callback with a forged OAuth state | INVALID_STATE, token endpoint calls: 0 | true |
| 9 | failure | Genuine callback URL replayed from a different browser | NONCE_MISMATCH | true |
| 10 | failure | Same callback used twice | ok then SESSION_REPLAYED | true |
| 11 | failure | Read-only handle tries to place an order | refused by gateway: SCOPE_DENIED | true |
| 12 | failure | Handle with every scope tries to change Dhan's static IP | refused by gateway: WRITE_BLOCKED, setIP calls reaching the broker: 0 | true |
| 13 | failure | Consumer running in live_read_only mode presents a fixture handle | refused by gateway: MODE_MISMATCH | true |
| 14 | failure | Fixture handle aimed at the real Upstox host | refused by gateway: HOST_NOT_ALLOWED | true |
| 15 | failure | Opening live_read_only mode without the consent phrase | CONFIG_INVALID | true |
| 16 | failure | Call after the Upstox token's 03:30 IST expiry | refused by gateway: AUTH_EXPIRED, profile calls reaching the broker: 0 | true |
| 17 | failure | Stored capability snapshots requested 18 hours after they were taken | dhan: was ok, now STALE_INPUT, refresh ok; upstox: STALE_INPUT | true |
| 18 | normal | User reauthorizes Upstox the next morning; the existing handle works again | generation 2 -> 3; same handle: forwarded, broker answered HTTP 200 | true |
| 19 | failure | Zerodha access revoked; dependent handle is refused | handles_revoked=1 secret_purged=true broker_revocation=confirmed; handle: refused by gateway: AUTH_REVOKED | true |
| 20 | failure | Dhan access revoked although Dhan has no revocation endpoint | handles_revoked=1 secret_purged=true broker_revocation=unsupported; handle: refused by gateway: AUTH_REVOKED | true |
| 21 | normal | Health reports per-account authorization state | status=ok authorized=1 reauthorization_required=1 revoked=2 | true |
| 22 | normal | No token, code, state, nonce or app secret appears in logs or stored files | findings=0 | true |

Leak check: 43 secrets searched for in 5 files and 9392 bytes of debug logs; 0 findings.

## Assumptions

- Broker authorization flows, token lifetimes, sandbox scope and static-IP rules are as documented by each broker on 2026-11-28. Brokers change these; recheck before relying on them.
- Indian brokers do not issue fine-grained OAuth scopes. The scopes here are defined and enforced by the gateway by classifying each outbound request; they are not broker-side permissions.
- Where a broker's response states no expiry, the documented daily cut-off is used. A timestamp with no zone is read as IST. Every source can only shorten a token's trusted life.
- Dhan redirects with only its own tokenId and no caller state, so a Dhan callback is bound by the gateway's browser cookie alone.
- The gateway is single-user and listens on loopback. It is not designed to be exposed to a network or shared between users.
- Anyone who can read both the vault file and its key can read the stored tokens. The key file's protection is the operating system's file permissions.
- An imported token is taken on the user's word: nothing is sent to the broker at import. The first time the broker rejects it the gateway expires it. Run a capability refresh after importing to find out at once.
- The stack and contracts follow plan.md's recommendations, which the plan itself labels as recommendations rather than confirmed requirements.

## Not verified

- No flow has been run against a live broker or a real account. Every result here comes from the offline synthetic fixture broker, which was written from the brokers' public documentation.
- Dhan: the documentation site could not be rendered when checked, so the consent flow was confirmed from the official DhanHQ-py client source. The field names of the /v2/profile and /v2/ip/getIP responses are unverified.
- Upstox and Groww: whether a static IP is required for order APIs was not confirmed from their documentation and is reported as unknown.
- Groww: documentation is inconsistent about MCX support; no MCX capability is asserted.
- Rate limits: in sandbox and live_read_only the gateway caps each broker at 3 requests per second (burst 5) across its own calls and consumers' calls. That is a conservative overall ceiling, not a model of each broker's per-endpoint limits, which were not all verified; a consumer must still respect those. The limiter is unit-tested but has never paced real broker traffic.
- Dependency vulnerability scanning (govulncheck) and third-party linters run only if installed; the report's checks section shows which ran. The core module has no third-party dependencies; the optional postgres module depends on pgx, which is not scanned unless govulncheck is installed.
- Sandbox and live_read_only modes: their host allowlists, mode separation and write blocking are tested against a stub transport. Neither mode has ever opened a real connection to a broker.
- Platforms: the suite, demo and report were run on one machine (the environment recorded under performance). The GitHub Actions workflow for this project has not been executed.
- The PostgreSQL store is verified only when its opt-in tests are run; see the PostgreSQL section of this report for whether they were in this run. Those tests use an embedded PostgreSQL 16; no other version and no managed service was tried.
- Browser behaviour: the redirect login was driven by tests and by curl with a cookie jar, not by a real browser against a real broker. The login cookie relies on SameSite=Lax cookies being sent on the broker's top-level redirect back to the loopback address.

## Scope limits

- No production trading. There is no live execution mode; live_read_only can never hold, grant or forward a write.
- No funds transfers, withdrawals or payouts. No such endpoint is classified, so any such request is denied.
- No automation of password, PIN, OTP or TOTP entry. Brokers' TOTP-based token endpoints are documented and deliberately not implemented.
- No change to broker settings. Static-IP configuration is read or attested, never written.
- No real holdings, account identifiers, contract notes or licensed market data in the repository; fixtures are synthetic.
- Public CI and the demo are offline. Any check against a real broker is opt-in, separate from CI, and not part of this report.
