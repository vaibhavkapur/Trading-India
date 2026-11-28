# Runbook

How to set up, run, reset and repair the gateway. Commands assume you are in `broker-authentication-gateway/`.

Only the `fixture` and `paper` procedures here have been run end to end. The `sandbox` and `live_read_only` procedures follow the code and the brokers' documentation and **have not been run against a broker**; treat the first real run as a test and expect to adjust.

## Setup

```bash
make setup     # prints the Go version and builds bin/authgateway
make test      # optional: the full suite, offline
```

Go 1.24 or later. The core module downloads nothing. The CLI reads configuration only from environment variables; it does not load a `.env` file. Copy `.env.example` to `.env`, edit it, and export it into your shell (`set -a; . ./.env; set +a`). `.env` is git-ignored. `bin/authgateway env` lists every variable.

Keep secrets (`AUTHGW_*_SECRET`, `AUTHGW_VAULT_PASSPHRASE`, `AUTHGW_ADMIN_TOKEN`, `AUTHGW_POSTGRES_DSN`) out of shell history and out of any file under version control.

## Mode configuration

`TRADING_MODE` selects the mode. One process serves one mode, and each mode keeps its data in `<AUTHGW_DATA_DIR>/<mode>/` (default `.authgw/<mode>/`). Changing mode never touches another mode's data.

### fixture (default) and paper

Nothing to configure. Both use the built-in synthetic broker; `paper` just keeps separate data. Real broker credentials in the environment are refused in these modes (`CONFIG_INVALID`), so that a synthetic run cannot pick them up by accident.

### sandbox (Upstox only)

1. In the Upstox developer console, create a sandbox app and generate a sandbox token.
2. Create a vault key and configure the mode:

   ```bash
   bin/authgateway genkey --out ~/.config/authgw/sandbox.key
   export TRADING_MODE=sandbox AUTHGW_SANDBOX_ENABLED=true
   export AUTHGW_VAULT_KEY_FILE=~/.config/authgw/sandbox.key
   ```

3. Register the account and import the token over stdin. Sandbox tokens have no daily cut-off, so declare the expiry the console shows unless the token is a JWT with its own `exp`:

   ```bash
   bin/authgateway account-add --broker upstox --label sandbox
   bin/authgateway token-import --account acct_... --expires-at 2026-12-28T00:00:00Z   # paste the token, then Ctrl-D
   ```

Only `orders.write` exists in this mode and only `api-sandbox.upstox.com` is reachable.

### live_read_only

1. Create an API app with each broker you want and register the callback URL exactly as `<AUTHGW_PUBLIC_BASE_URL>/callback/<broker>`, for example `http://127.0.0.1:8787/callback/upstox`. Per-broker prerequisites are in [broker-matrix.md](broker-matrix.md).
2. Configure:

   ```bash
   bin/authgateway genkey --out ~/.config/authgw/live.key
   export TRADING_MODE=live_read_only
   export AUTHGW_LIVE_READ_ONLY_CONSENT=read-only-access-to-my-own-accounts
   export AUTHGW_VAULT_KEY_FILE=~/.config/authgw/live.key
   export AUTHGW_ADMIN_TOKEN="$(openssl rand -hex 24)"
   export AUTHGW_UPSTOX_CLIENT_ID=...      # and the matching secret; same pattern for other brokers
   ```

3. `bin/authgateway account-add --broker upstox --label main`, then `bin/authgateway serve` and open the printed `login_url`.

Brokers without a configured app are simply unavailable. With none configured the gateway refuses to start. If a broker requires an `https` callback, put `AUTHGW_PUBLIC_BASE_URL` on an `https` URL that reaches the loopback listener; the nonce cookie is then marked `Secure`.

### Vault keys

- `genkey` writes a new key with owner-only permissions and refuses to overwrite a file.
- Use one key file per mode. Keep it outside the repository and outside `AUTHGW_DATA_DIR`, and back it up separately from the data.
- A missing key file in `sandbox` or `live_read_only` is an error; the gateway never creates one for you there.
- `AUTHGW_VAULT_PASSPHRASE` (16 characters or more) is the alternative. Setting both is refused.
- A key file that group or others can read is refused. Fix with `chmod 600`.

## Logging in

| Broker | Command | What you do |
|---|---|---|
| Upstox, Zerodha, Dhan | `serve`, then open `login_url` | Log in and consent on the broker's page. You have 10 minutes (`AUTHGW_SESSION_TTL`). Use the same browser throughout. |
| Groww | `key-login --account ID` | First approve the API key on Groww for the day. Without that the broker refuses and the gateway reports `TOKEN_EXCHANGE_FAILED`; any existing token is left alone. |
| Upstox, Dhan, Groww | `token-import --account ID [--expires-at T]` | Generate a token in the broker's console and paste it on stdin. It is never echoed and never accepted as an argument. |

An imported token is **not checked against the broker at import**. A wrong or dead token is discovered on the first broker call, which returns 401 and expires it.

Tokens last until the broker's daily cut-off (see the matrix). After that the account shows `reauthorization_required` and every handle is refused with `AUTH_EXPIRED` until you log in again. Handles survive a reauthorization; you do not need to grant them again.

## Day-to-day

```bash
bin/authgateway status                                   # health and per-account state
bin/authgateway token --account ID                       # expiry, scopes, mode
bin/authgateway capabilities --account ID --refresh      # run the read-only probes
bin/authgateway handle-grant --account ID --consumer NAME --scopes profile.read,portfolio.read [--ttl 8h]
bin/authgateway handle-list --account ID
bin/authgateway handle-revoke --id HANDLE_ID
bin/authgateway audit --limit 50
```

The CLI opens the data directory itself and takes its lock. While `serve` is running, use the admin HTTP endpoints instead (same operations; see the README) or stop `serve` first. On platforms without `flock` (anything that is not Unix-like) the lock is not enforced: do not run two gateway processes on one data directory there.

**Static-IP evidence.** After you configure a static IP in the broker's console, record it:

```bash
bin/authgateway attest-static-ip --account ID --configured=true --ip 203.0.113.7 --reference "console, 2026-11-28"
```

Only a masked address is stored. The attestation appears in the **next** capability snapshot (`capabilities --refresh`), not in ones already taken. This command changes nothing at the broker, and nothing in the gateway can.

### Fixture mode after a restart

In `fixture` and `paper` the synthetic broker keeps its sessions in memory. After the process exits, the next call that reaches the synthetic broker gets a 401, the gateway expires the token, and the account shows `reauthorization_required`. This is the same path a real master logout takes. Log in again; existing handles then work.

## Revocation

```bash
bin/authgateway revoke --account ID --reason "laptop replaced"
```

This marks the token revoked, revokes every handle for the account, asks the broker to end the session where it has a call for that, deletes the secret from the vault, and deletes the account's capability snapshots. The output's `broker_revocation` field says what the broker did:

| Value | Meaning | What to do |
|---|---|---|
| `confirmed` | The broker ended the session | Nothing |
| `unsupported` | The broker has no revocation call (Dhan, Groww) | Revoke on the broker's site if you need it ended before it lapses |
| `failed` | The broker did not confirm | Revoke on the broker's site |
| `not_attempted` | The token had already expired | Nothing |

Local access ends in all four cases. Revoked handles stay revoked after you log in again; grant new ones.

## Local reset

To start a mode from scratch, stop the gateway and delete that mode's directory:

```bash
rm -rf .authgw/fixture          # or paper, sandbox, live_read_only
```

`make clean` removes only `bin/` and `reports/raw/`. It never touches `.authgw/`.

Before resetting `live_read_only` or `sandbox`, run `revoke` for each account so the broker-side session is ended too.

## Data deletion

What the gateway stores, and how to remove it:

| Data | Where | Remove with |
|---|---|---|
| Access tokens (encrypted) | `<data dir>/<mode>/vault-<mode>.json` | `revoke` (per account) or delete the mode directory |
| Token metadata, sessions, handles, capability snapshots | `state.json`, or schema `authgw_<mode>` in PostgreSQL | Delete the mode directory, or `DROP SCHEMA authgw_<mode> CASCADE` |
| Audit trail | `audit.jsonl`, or table `audit` | As above. There is no command to delete single events. |
| Vault key | Where you put it; in offline modes `<mode>/vault.key` | Delete the file. Every secret sealed with it becomes unreadable. |
| Broker app credentials | Your environment only | Unset them; revoke the app in the broker's console |

Expired tokens' secrets are deleted automatically (on the next access check, or by the sweep that `serve` runs every `AUTHGW_SWEEP_INTERVAL`; `bin/authgateway sweep` does it on demand). Login sessions older than 24 hours are pruned by the same sweep. Metadata of ended tokens is kept for the audit trail and contains no secret.

Deleting local data does not end a session at the broker. Use `revoke` first, or the broker's own site.

## Recovery

| Situation | What happens | Recovery |
|---|---|---|
| Vault key lost or wrong | The gateway refuses to open (`VAULT_ERROR`) | Restore the key from backup. If it is gone, delete the mode's `vault-<mode>.json` and log in again; the tokens are unrecoverable by design. |
| `state.json` corrupt | The gateway refuses to open rather than start empty | Restore from backup, or delete the mode directory and register accounts again. Account IDs come out the same for the same broker, mode and label. |
| Vault file corrupt | `VAULT_ERROR` on open | Delete `vault-<mode>.json` and log in again |
| Metadata present, secret missing | Requests fail with `AUTH_REQUIRED` | Log in again |
| Crash mid-write | Files are written to a temporary name and renamed, so the previous version is intact | Restart |
| Stale lock after a crash | The lock is an OS file lock and is released when the process dies | Restart |
| Data restored from an old backup | Tokens in it have probably expired | Log in again |

Back up the mode directory and the key file together in time but in different places. A backup of the directory alone is useless without the key, which is the point.

## Diagnosing failures

Every error has a stable code. `bin/authgateway audit` shows the code and a correlation ID for each failed action; the same ID is in the log line and the HTTP response header `X-Correlation-ID`.

| Code | Usual cause | Fix |
|---|---|---|
| `CONFIG_INVALID` | Missing key or consent phrase, non-loopback listen address, real credentials in an offline mode, no broker configured | The message names the variable |
| `CONFLICT` on start | Another gateway process holds the data directory | Stop it, or use its HTTP API |
| `INVALID_STATE` | Callback for a login this gateway did not start, or started in another mode | Start the login again from `login_url` |
| `NONCE_MISMATCH` | Callback arrived in a different browser or profile, or cookies are blocked for the loopback address | Use one browser from start to finish |
| `SESSION_EXPIRED` | More than 10 minutes between start and callback | Start again |
| `SESSION_REPLAYED` | The callback URL was loaded twice (refresh, back button) | Harmless if the first load succeeded; check `token` |
| `CALLBACK_DENIED` | You declined on the broker's page, or the broker reported an error | Start again |
| `TOKEN_EXCHANGE_FAILED` | Wrong app secret, redirect URL not exactly as registered, Groww key not approved today | Check the app's settings in the broker's console |
| `TOO_MANY_PENDING_SESSIONS` | 32 logins started and not finished | Wait for them to expire |
| `EXPIRY_UNKNOWN` | Imported token with no way to tell when it ends | Pass `--expires-at` |
| `AUTH_REQUIRED` | No token for the account yet | Log in |
| `AUTH_EXPIRED` | Token past the broker's cut-off, broker returned 401, or the handle's own TTL passed | Log in again; grant a new handle if the handle expired |
| `AUTH_REVOKED` | Account or handle was revoked | Log in and grant a new handle |
| `MODE_MISMATCH` | Adapter declared a different mode from the gateway's | Fix the adapter's configuration. This is the guard against a sandbox adapter reaching live. |
| `PERMISSION_DENIED` | Handle used by a consumer it was not granted to; admin token missing or wrong; capability not enabled on the account | Use the right handle or token |
| `SCOPE_DENIED` | Endpoint needs a scope the handle lacks, or the gateway has no classification for the endpoint | Grant a handle with the scope. Unclassified endpoints need a code change in the connector. |
| `WRITE_BLOCKED` | A write in `live_read_only`, or an endpoint that is refused in every mode (static-IP change, session, funds) | By design |
| `HOST_NOT_ALLOWED` | Request to a host outside the broker's allowlist for this mode, or plain `http` in a networked mode | Fix the adapter's base URL |
| `STALE_INPUT` | Capability snapshot older than 12 hours, taken under an earlier login, or never taken | `capabilities --refresh` |
| `SOURCE_UNAVAILABLE` | Broker unreachable or timing out (10 s per call) | Retry later. `authgw_broker_requests_total` shows the outcome codes. |
| `UNSUPPORTED_CAPABILITY` | The broker or account does not offer it, or it is `unknown` | Check the snapshot's evidence for the capability |
| `VAULT_ERROR` | Wrong key, corrupt file, permissions too open | See Recovery |

For more detail set `AUTHGW_LOG_LEVEL=debug`. Debug logs are redacted the same way as the rest.

A broker 429 is passed to the adapter unchanged and counted in `authgw_broker_rate_limited_total`. The gateway's own limiter (3 requests a second, burst 5, per broker, networked modes only) is a ceiling and not a statement of any broker's real limit.

## PostgreSQL (optional)

The default file store needs nothing. To keep metadata in PostgreSQL instead:

```bash
make setup-postgres      # downloads pgx; needs network once
make build-postgres      # builds bin/authgateway-pg
export AUTHGW_STORE=postgres
export AUTHGW_POSTGRES_DSN='postgres://user@127.0.0.1:5432/authgw?sslmode=disable'
bin/authgateway-pg serve
```

`authgateway-pg` takes the same commands as `authgateway`. It creates and migrates schema `authgw_<mode>` on start. The plain `authgateway` binary has no driver and says so if `AUTHGW_STORE=postgres`. Secrets stay in the local vault file either way; PostgreSQL holds only metadata and the audit trail.

To test the store against a real server:

```bash
make integration-test-postgres
```

By default this starts an embedded PostgreSQL 16 on loopback; the first run downloads its binaries. To use your own server set `AUTHGW_TEST_POSTGRES_DSN` and `AUTHGW_TEST_POSTGRES_DESTRUCTIVE=1`. The second variable is required because the tests **drop and recreate** all four `authgw_<mode>` schemas. Never point them at a database a gateway is using.

## Verification commands

| Command | What it proves |
|---|---|
| `make lint` | Formatting, `go vet`, no third-party modules in the core, secret scan, generated files current. Optional tools are reported as skipped when absent. |
| `make test` | All tests with the race detector, offline |
| `make integration-test` | The cross-component suites only (required scenarios, HTTP API, CLI, demo, example), one line per test |
| `make demo` | The 22-step scripted flow |
| `make demo-http` | The flow over a real loopback listener |
| `make report` | All of the above into `reports/validation-report.{json,md}` |
| `make ci` | lint, test, demo, demo-http, report |
| `make generate` | Regenerate `docs/broker-matrix.md` and `.env.example` after changing a connector descriptor or a variable |
