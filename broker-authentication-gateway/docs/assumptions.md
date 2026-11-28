# Assumptions, checks and sources

What this project takes as given, what was actually checked and where, and what was not checked. Dates are the day the check was made.

## Summary

- Broker documentation was read on **2026-11-28**. Brokers change their APIs; recheck before relying on anything here.
- **No flow has been run against a live broker, a broker sandbox or a real account.** Every test result comes from the synthetic fixture broker in `internal/fixturebroker`, which was written from the documentation below. If the documentation was misread, the fixture broker and the connector share the mistake and the tests will not catch it.
- The first run in `sandbox` or `live_read_only` should be treated as a test of the connector, with a read-only handle.

## Broker documentation checked

The per-broker detail (flows, prerequisites, what is never automated) is generated from the connector descriptors into [broker-matrix.md](broker-matrix.md). The facts the implementation depends on:

### Upstox

| Fact relied on | Source |
|---|---|
| OAuth 2 authorization code flow with a `state` parameter; dialog at `/v2/login/authorization/dialog`, single-use code exchanged at `/v2/login/authorization/token` | <https://upstox.com/developer/api-documentation/authentication/>, <https://upstox.com/developer/api-documentation/get-token/> |
| Access token expires at 03:30 IST the day after it is generated | <https://upstox.com/developer/api-documentation/authentication/> |
| The token response also carries an `extended_token`; the gateway discards it | <https://upstox.com/developer/api-documentation/get-token/> |
| `DELETE /v2/logout` ends the session | <https://upstox.com/developer/api-documentation/logout/> |
| `GET /v2/user/profile` returns exchanges, products, order types and account status | <https://upstox.com/developer/api-documentation/get-profile/> |
| Sandbox on `api-sandbox.upstox.com` covers place, modify and cancel order only; sandbox tokens are generated in the console, last 30 days and cannot be used for live calls | <https://upstox.com/developer/api-documentation/sandbox/> |
| Host names | <https://github.com/upstox/upstox-python/blob/master/upstox_client/configuration.py> |

Not confirmed: whether Upstox requires a static IP for order APIs. Reported as `unknown`.

### Zerodha Kite Connect

| Fact relied on | Source |
|---|---|
| Login at `kite.zerodha.com/connect/login?v=3&api_key=...`; redirect carries `request_token`; exchange at `POST /session/token` with `checksum = SHA-256(api_key + request_token + api_secret)` | <https://kite.trade/docs/connect/v3/user/> |
| No `state` parameter; `redirect_params` is echoed back, and the redirect URL is fixed on the app | same |
| Access token expires at 06:00 IST the next day, or earlier on logout | same |
| `DELETE /session/token` invalidates the token; `GET /user/profile` returns exchanges, products and order types | same |
| Static IP required for API order placement from 1 April 2026; set in the developer profile; no read API | <https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip> |

No sandbox is documented, so `sandbox` mode is unsupported for Zerodha. Tokens are issued only by the login flow, so import is refused.

### Dhan

| Fact relied on | Source |
|---|---|
| API key consent flow: `generate-consent`, browser `consentApp-login`, redirect with `tokenId`, `consumeApp-consent` | <https://dhanhq.co/docs/v2/authentication/>, <https://github.com/dhan-oss/DhanHQ-py/blob/main/src/dhanhq/auth.py> |
| Access tokens are valid for 24 hours | <https://dhan.co/support/platforms/dhanhq-api/what-is-the-maximum-validity-of-an-api-access-token-in-dhan-apis/> |
| Static IP required for order APIs; `getIP` reads it, `setIP` and `modifyIP` change it | <https://dhanhq.co/docs/v2/authentication/>, <https://dhanhq.co/docs/v2/releases/> |

The Dhan documentation site did not render when read directly on the check date. The flow was confirmed from the official DhanHQ-py client source and from indexed copies of the documentation. **The field names in the `/v2/profile` and `/v2/ip/getIP` responses are unverified**; the connector parses them leniently and reports `unknown` for anything it does not find. No revocation endpoint was verified. No sandbox is assumed, following the repository's engineering contract.

### Groww

| Fact relied on | Source |
|---|---|
| Daily approval of the API key on Groww, then `POST /v1/token/api/access` with `key_type: approval` and `checksum = SHA-256(secret + timestamp)` | <https://groww.in/trade-api/docs/curl>, <https://groww.in/trade-api/docs/python-sdk> |
| Access tokens expire daily at 06:00 IST | same |
| Token request limits of 5 per second, 30 per minute, 150 per 24 hours | same |

Not confirmed: a read endpoint for account status, a revocation API, a static-IP rule, and MCX support (the two documentation pages disagree). The capability snapshot for Groww is therefore documented defaults labelled as such, with those items `unknown`. The endpoint classification table for Groww is an initial, unverified set; anything not in it is refused.

## Existing foundation inspected

The plan asks to inspect existing interfaces, tests and licensing before reusing the user's earlier work.

- Repository: <https://github.com/vaibhavkapur/Trading-Software>, branch `main` at commit `43b743c0e461fb93f512ba4d56e4aba695cc7f42`, read on 2026-11-28.
- Relevant project: `projects/17-multi-broker-trading-gateway`. It is a Go 1.24, standard-library-only order-routing gateway with a mock and two simulated brokers. Its `src/security` package has `SecretString`, a `Credential` with a validity check, an in-memory `SecretManager`, redaction and an execution policy; its `src/broker` package has an `Adapter` interface for orders and health.
- It has no OAuth callback, no session or state handling, no persistent vault and no capability discovery, which are the substance of this project.
- Licensing: there is no `LICENSE` or `COPYING` file at the repository root or in that project, and its own `docs/dependency_and_ip_audit.md` records the licensing and IP terms as unresolved.

**Decision: nothing was copied and nothing was integrated.** With no licence and little overlap, an adapter or shared package was not justified. The ideas that overlap (a secret type that redacts itself, an adapter interface) are implemented here independently. If that repository gains a licence, its `SecretManager` interface would be the natural place to plug this vault in.

Nothing from SAAT or any employer was used or inferred.

## Design assumptions

- **Stack.** The plan lists Go, a local encrypted vault or OS keychain, an OAuth callback and PostgreSQL as recommendations, not confirmed requirements. Built: Go, an encrypted file vault, the callback, and a file metadata store by default with PostgreSQL as an option. PostgreSQL is optional because the MVP has to run offline from a clean checkout with nothing installed.
- **Scopes are the gateway's own.** These brokers do not issue fine-grained OAuth scopes. `profile.read`, `orders.write` and the rest are enforced by classifying each outbound request, not by the broker.
- **Expiry.** Where a broker's response gives no expiry, the documented daily cut-off is used. A timestamp with no zone is read as IST. Any source can shorten a token's trusted life; none can extend it.
- **Imported tokens are taken on your word.** Nothing is sent to the broker at import. Run `capabilities --refresh` afterwards to find out at once whether the token works.
- **Single user, loopback.** The gateway is not designed to be exposed to a network or shared.
- **Key protection.** Anyone who can read both the vault file and its key can read the tokens. The key file is protected only by file permissions; an OS keychain is planned.
- **Rate limit.** 3 requests a second with a burst of 5 per broker in networked modes. This is a conservative ceiling chosen here, not any broker's documented limit.
- **Fixtures.** Everything in `fixtures/` is synthetic and marked so. Fixture credentials carry the prefix `fxapp-` or the word `synthetic`, which is also what the secret scanner uses to tell them from real ones.

## What was verified, and how

| Claim | Evidence | Where it ran |
|---|---|---|
| The five required scenarios hold | `gateway/scenario_test.go`; each was also checked by breaking the property and seeing the test fail | go1.27.1, darwin/arm64, with `-race` |
| Unit, contract, integration, CLI, HTTP tests pass | `make test` | same; the core module's tests also on go1.24.0 without `-race` |
| The demo's 22 steps, 12 of them failures, match | `make demo`, `reports/demo-transcript.txt` | same |
| The flow works over a real listener | `make demo-http` | same, loopback |
| The file and SQL stores behave the same | `internal/store/storetest` | file and memory in `make test`; SQL against an embedded PostgreSQL 16 on loopback, opt-in |
| No credential in the tree | `cmd/secretscan`, and `TestScenario_RepositoryHoldsNoSecrets` | every `make lint` and `make test` |
| Performance figures | `make report`, `performance` section, with workload, seed, units and environment | one short run on one machine; no baseline exists |

## Not verified

- Any connector against its broker: request formats, response parsing, error mapping, real expiry behaviour, real revocation.
- `sandbox` and `live_read_only` beyond a stub transport. Neither has opened a connection to a broker.
- The rate limiter against real traffic.
- Any platform other than macOS on arm64. The CI workflow (`.github/workflows/broker-authentication-gateway.yml`) has not been executed on GitHub, so Linux is untested.
- PostgreSQL other than the embedded version 16 used for the opt-in tests. No managed service, no other version.
- Dependency and vulnerability scanning. `govulncheck`, `staticcheck`, `golangci-lint` and `gitleaks` were not installed where the report was produced; `make lint` records each as skipped. The core module has no third-party dependencies. The optional `postgres` module depends on pgx, which has not been scanned.
- Browser behaviour beyond curl with a cookie jar. The nonce cookie relies on `SameSite=Lax` cookies being sent on the broker's top-level redirect back to loopback, which is standard but was not tested in a real browser against a real broker.

The same list is exported in the `unverified` field of `reports/validation-report.json`.
