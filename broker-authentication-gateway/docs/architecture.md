# Architecture

This describes the gateway as built. For how to operate it see [runbook.md](runbook.md); for what was and was not checked against the brokers see [assumptions.md](assumptions.md).

## Shape

```mermaid
flowchart TB
    subgraph process [One gateway process = one mode]
        CLI[internal/cli] --> GW
        HTTP[internal/httpapi<br/>loopback only] --> GW
        ADP[Adapter in the same process] -->|gateway.Client| GW
        GW[gateway<br/>configuration, wiring] --> SVC[internal/service]
        SVC --> CONN[internal/broker<br/>connectors, host policy,<br/>endpoint classification]
        SVC --> VAULT[internal/vault<br/>AES-256-GCM]
        SVC --> STORE[internal/store<br/>file or SQL]
        SVC --> RED[internal/redact]
    end
    CONN -->|offline modes: in-memory| FX[internal/fixturebroker]
    CONN -->|sandbox, live_read_only: HTTPS,<br/>allowlisted hosts| BRK[Broker APIs]
```

`gateway` is the only package other Go code imports, together with `contract`. Everything under `internal/` is private. The PostgreSQL driver lives in a separate module (`postgres/`) so that the core module has no third-party dependencies.

## Contracts

`contract/contract.go` defines the types other projects depend on. Each carries a `schema_version`, has a `Validate` method that is called at every boundary (store writes, HTTP input, report input), and has a golden JSON file in `fixtures/contracts/` that the contract tests decode, validate and re-encode byte for byte.

| Type | Schema version | Holds |
|---|---|---|
| `BrokerAccountRef` | `bag.broker_account_ref/v1` | A local reference to one of your accounts: broker, mode, label. The ID is `acct_` plus a hash of those three, so it is stable across reinstalls and says nothing about the broker's client ID. |
| `AuthSession` | `bag.auth_session/v1` | One login attempt. Stores SHA-256 hashes of `state` and `nonce`, never the values. |
| `TokenMetadata` | `bag.token_metadata/v1` | `expires_at`, `expiry_basis`, `scopes`, `mode`, status, generation, source. Never the token. |
| `ScopedHandle` | `bag.scoped_handle/v1` | What one named consumer may do with one account. |
| `CapabilitySnapshot` | `bag.capability_snapshot/v1` | What read-only probes observed, with evidence per capability and a `stale_after` time. |
| `AuditEvent` | `bag.audit_event/v1` | One redacted, sequenced record. |
| `HealthReport` | `bag.health_report/v1` | Component and per-account state. |

Unknown is a value, not an absence. A capability is `supported`, `unsupported`, `not_entitled` or `unknown`; `expires_at` may be `null` with `expiry_basis: "unknown"`. Neither is ever coerced: a token whose expiry cannot be established is refused with `EXPIRY_UNKNOWN`, and `RequireCapability` on an `unknown` capability fails with `UNSUPPORTED_CAPABILITY`.

Errors are `contract.Error{Code, Message, Retryable}`. Messages are written to be shown to a person and never include a credential, a broker response body, or a file path. Codes group as:

| Kind | Codes |
|---|---|
| Invalid input and configuration | `INVALID_INPUT`, `CONFIG_INVALID`, `UNKNOWN_BROKER`, `NOT_FOUND`, `CONFLICT` |
| Missing capability, stale or unavailable input | `MODE_UNSUPPORTED`, `UNSUPPORTED_CAPABILITY`, `STALE_INPUT`, `SOURCE_UNAVAILABLE` |
| Login | `INVALID_STATE`, `NONCE_MISMATCH`, `SESSION_EXPIRED`, `SESSION_REPLAYED`, `CALLBACK_DENIED`, `TOKEN_EXCHANGE_FAILED`, `TOO_MANY_PENDING_SESSIONS` |
| Permission | `AUTH_REQUIRED`, `AUTH_EXPIRED`, `AUTH_REVOKED`, `EXPIRY_UNKNOWN`, `MODE_MISMATCH`, `SCOPE_DENIED`, `WRITE_BLOCKED`, `HOST_NOT_ALLOWED`, `PERMISSION_DENIED` |
| Internal | `VAULT_ERROR`, `INTERNAL_ERROR` |

## Login

Three ways a token can arrive. All of them need you to act on the broker's own site; the gateway never sees a password, PIN or OTP.

| Flow | Brokers | Your step |
|---|---|---|
| Redirect and callback | Upstox, Zerodha, Dhan | Log in and consent on the broker's page |
| Key approval | Groww | Approve the API key on Groww that day, then ask the gateway to request a token |
| Import over stdin | Upstox, Dhan, Groww | Generate a token in the broker's console and paste it into `token-import` |

### Redirect and callback

```mermaid
sequenceDiagram
    participant U as Browser
    participant G as Gateway
    participant B as Broker
    U->>G: GET /v1/login/start?account=acct_...
    Note over G: mint state and nonce (256 bits each),<br/>store only their SHA-256, session expires in 10 min
    G-->>U: 302 to broker, Set-Cookie nonce (HttpOnly, SameSite=Lax,<br/>Path=/callback/{broker})
    U->>B: log in, consent (the gateway is not involved)
    B-->>U: 302 /callback/{broker}?code=...&state=...
    U->>G: GET /callback/{broker} with the cookie
    Note over G: 1 find session by state hash, same broker and mode<br/>2 compare nonce hash in constant time<br/>3 pending and unexpired<br/>4 compare-and-set to consumed: single use
    G->>B: exchange code, once, no retry
    B-->>G: token
    Note over G: choose expiry, seal in vault, write metadata, retire previous token
    G-->>U: 200 "authorized" page with metadata only
```

How the callback is bound to the session depends on what the broker echoes back:

| Broker | Binding | Why |
|---|---|---|
| Upstox | `state` query parameter | Standard OAuth 2 `state` |
| Zerodha | `state` inside `redirect_params` | Kite Connect has no `state`; it echoes `redirect_params` |
| Dhan | Nonce cookie only | Dhan's consent redirect returns only `tokenId` |

The nonce cookie is checked for all three. It is what stops a callback URL captured from one browser being completed in another, and for Dhan it is the only binding there is. A nonce mismatch leaves the session pending, so someone replaying a stolen URL cannot burn your login. A broker-reported denial consumes the session.

Failures map to `INVALID_STATE` (no matching session, or wrong broker or mode), `NONCE_MISMATCH`, `SESSION_EXPIRED`, `SESSION_REPLAYED`, `CALLBACK_DENIED` and `TOKEN_EXCHANGE_FAILED`. The raw callback query is never logged; the code is registered with the redactor before anything else happens.

### Expiry

`chooseExpiry` takes the earliest of: the expiry in the broker's response, the `exp` claim if the token is a JWT, the broker's documented daily cut-off (for example 03:30 IST for Upstox, 06:00 IST for Zerodha and Groww, 24 hours for Dhan), and an expiry you declare on import. A source can shorten the trusted life and never extend it. The winning source is recorded as `expiry_basis`. If no source applies the token is refused.

Imported tokens are not checked against the broker at import time. The first broker call that returns 401 expires them.

## Vault

One file per mode, `vault-<mode>.json`, schema `bag.vault/v1`, mode `0600` in a `0700` directory.

- Cipher: AES-256-GCM with a random 96-bit nonce per record.
- Key: from a 32-byte key file through HKDF-SHA256 with info `bag/vault/v1/<mode>`, or from a passphrase through PBKDF2-HMAC-SHA256 with 600,000 iterations and a per-vault salt.
- Additional authenticated data: the mode and the record ID. A record copied into another mode's vault, or under another ID, fails to decrypt.
- Opening fails closed on a wrong key (a sealed check value is verified), a file from another mode, or permissions that let group or others read.
- Writes go to a temporary file and are renamed into place.

In `fixture` and `paper` a key file is created automatically inside the mode's directory. In `sandbox` and `live_read_only` you must supply the key; a missing key file is an error and is never created for you.

The metadata store never holds a secret. `TokenMetadata.ID` is the vault record ID.

## The access decision

Every request made through a handle, and every dry-run `Check`, goes through `Service.authorize`:

| Step | Refusal |
|---|---|
| Handle exists | `NOT_FOUND` |
| Handle not revoked | `AUTH_REVOKED` |
| Handle's mode equals the caller's declared mode and the gateway's | `MODE_MISMATCH` |
| Caller is the consumer the handle was granted to | `PERMISSION_DENIED` |
| Handle's own TTL not passed | `AUTH_EXPIRED` |
| Account has a current token | `AUTH_REQUIRED` |
| Token's mode matches | `MODE_MISMATCH` |
| Token active and more than 60 s from expiry | `AUTH_EXPIRED`, `AUTH_REVOKED` |
| URL host and scheme on the allowlist for this broker and mode | `HOST_NOT_ALLOWED` |
| Endpoint is not on the connector's deny list (session, static-IP change, funds) | `WRITE_BLOCKED` |
| Endpoint is classified to a scope | `SCOPE_DENIED` |
| That scope is permitted in this mode | `WRITE_BLOCKED` |
| The broker's connector offers that scope in this mode | `SCOPE_DENIED` |
| Handle and token both hold the scope | `SCOPE_DENIED` |
| Credential is in the vault and decrypts | `AUTH_REQUIRED` if absent, else `VAULT_ERROR` |

The decision is made per request, not when the client is created, so expiry and revocation take effect on the next call. Denials are audited as `access.deny`; identical repeats are coalesced with a `suppressed_repeats` count so a retrying consumer cannot flood the trail.

On a permitted request the transport clones it, deletes `Authorization`, `Proxy-Authorization`, `Cookie`, `access-token`, `client-id` and `x-api-key`, lets the connector attach the credential in the broker's format, waits on the rate limiter, and sends it once. It never follows redirects and never retries. Broker responses pass through unchanged, with two side effects: a 401 expires the token (the broker ended the session), and a 429 is counted.

Scopes are `profile.read`, `portfolio.read`, `orders.read`, `marketdata.read` and `orders.write`. Classification is an explicit table of method and path prefix per connector; anything not in the table has no scope and is refused.

## Mode separation

| What | How it is separated |
|---|---|
| Storage | `<data dir>/<mode>/` with its own `state.json`, `audit.jsonl` and `LOCK`; with PostgreSQL, schema `authgw_<mode>`. Both stores refuse a record whose mode is not theirs. |
| Secrets | Own vault file, own derived key, mode bound into every record. |
| Transport | Offline modes use an in-memory transport that can only reach the fixture broker. Networked modes use an HTTPS-only transport whose host policy is built from the connector's endpoints for that mode. |
| Hosts | `sandbox`: `api-sandbox.upstox.com`. `live_read_only`: `api.upstox.com`, `kite.zerodha.com` and `api.kite.trade`, `auth.dhan.co` and `api.dhan.co`, `api.groww.in`. There is no fallback from one to another. |
| Scopes | `sandbox` permits only `orders.write`. `live_read_only` permits only read scopes. |
| Opt-in | `sandbox` needs `AUTHGW_SANDBOX_ENABLED=true`. `live_read_only` needs the consent phrase. Both need a vault key and at least one configured broker. |

A sandbox token cannot authenticate a live request for four independent reasons: the live gateway cannot decrypt the sandbox vault, the store rejects the record, the handle and token carry `mode: sandbox`, and the live host is not on the sandbox allowlist.

## Capabilities and static-IP evidence

`Capabilities(refresh=true)` runs the connector's probes: `GET` on the profile endpoint for Upstox, Zerodha and Dhan, plus `GET /v2/ip/getIP` for Dhan. Groww has no read endpoint the gateway could verify, so its snapshot holds documented defaults labelled as such, with account status `unknown`. Probes are safe reads, so one transient 502, 503 or 504 is retried once; a 429 is not. The result is a `CapabilitySnapshot`:

- Each capability has a status and an `evidence` string naming the call it came from.
- If some probes fail the snapshot is `partial` and the affected capabilities are `unknown`. If all fail there is no snapshot and the error is `SOURCE_UNAVAILABLE`.
- A snapshot goes stale after 12 hours, or as soon as the token it was taken under is no longer the current active one. A stale snapshot is never returned: reading it, or calling `RequireCapability`, fails with `STALE_INPUT` until you refresh.
- `RequireCapability` passes only on `supported`. `not_entitled` fails with `PERMISSION_DENIED`; `unsupported`, `unknown` and not observed fail with `UNSUPPORTED_CAPABILITY`.
- The store keeps the five most recent per account. Revoking an account deletes them.

Static-IP evidence is `requirement`, `configured` (`yes`, `no`, `unknown`), `evidence_source` (`broker_api_read`, `user_attestation`, `none`) and masked addresses. Where the broker has no read API, `attest-static-ip` records what you say you configured, and the next snapshot carries it labelled as an attestation. The gateway never calls an endpoint that sets or changes an IP; those paths are on the deny list.

## Health, audit and metrics

- `GET /healthz` is liveness. `GET /v1/health` reports store, vault and audit components and, per account, `authorized`, `reauthorization_required`, `revoked` or `not_authorized`, seconds to expiry, active handles and capability age. It returns 503 when a component is degraded.
- The audit trail is append-only with a sequence number. Detail keys come from a fixed allowlist, so a new call site cannot add free-form data by accident. Every value is passed through the redactor.
- Correlation IDs are `cid_` plus random hex, generated per request, or taken from `X-Correlation-ID` if that is 8 to 64 letters, digits, `_` or `-`. They contain no account data.
- `GET /metrics` is Prometheus text format. Labels are broker, outcome code, scope and stage; never an account or handle ID.
- Logs are structured (`log/slog`) through a handler that replaces every registered secret, anything shaped like a bearer token or JWT, and the values of credential-named parameters such as `access_token`, `code` and `state`.

## Storage

`store.Store` has two implementations that pass the same conformance suite (`internal/store/storetest`):

- **File** (default): one JSON document written atomically, plus an append-only audit file, guarded by a lock file so two processes cannot open the same mode.
- **SQL**: written against `database/sql` with migrations in `internal/store/migrations/`. The `postgres` module supplies the pgx driver and the `authgateway-pg` binary.

State transitions that must be exclusive (consuming a session, changing a token's status) are compare-and-set in both.

## Threat model

| Threat | Mitigation |
|---|---|
| Forged or cross-site callback | Single-use `state` matched by hash, session bound to broker and mode |
| Callback URL stolen and replayed elsewhere | Nonce cookie bound to the starting browser; single use |
| Token read from disk, a backup or Git | Encrypted vault, `0600`, key outside the repository, `.gitignore`, secret scan in `make lint` |
| Token in logs, errors or audit | `redact.Secret` type that prints as `[REDACTED]`, registry scrubbing in the log handler, allowlisted audit keys |
| Adapter exceeds its remit | Per-consumer handle, scope check on every request, unclassified endpoints refused |
| Adapter redirected to another host with the credential | Host allowlist; redirects never followed; consumer-set credentials stripped |
| Sandbox credential used live, or the reverse | Mode separation above |
| Stale session used after logout elsewhere | Expiry from the earliest source, 60 s skew, broker 401 expires the token |
| Another local process calling the admin API | Loopback only, `Host` header check, bearer token of at least 32 characters compared in constant time; admin endpoints are off when no token is set |
| Ambiguous write repeated | The exchange and every consumer request are sent exactly once |

Out of scope: a compromised local user account or machine, and the security of the broker's own login.

## Known limits

- An adapter must run in the gateway's process to send requests. Out-of-process adapters can only ask for decisions.
- Revocation at the broker is best effort. Dhan and Groww have no revocation call the gateway could verify; the result says so and the token may remain valid there until it lapses.
- The file store is single-process. Use the HTTP API while `serve` is running.
- In `fixture` and `paper` the synthetic broker's sessions live in memory, so they do not survive a restart.
