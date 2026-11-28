# Running and recovering the margin preview

## Local replay

Run `make setup` with Python 3.12. The pinned manifest covers the API, server, test client, linter and secret scanner. To prepare a disconnected machine, run `make wheels PYTHON=python3.12` on the same OS, architecture and Python version with package-index access. Copy the resulting wheelhouse, then run `make setup WHEELHOUSE=/path/to/wheels PYTHON=python3.12` with `PIP_NO_INDEX=1`. A venv created with a different Python version must be recreated.

Run `make lint`, `make test`, `make integration-test`, `make security`, `make demo` and `make report` separately, or use `make check` for all checks and the report. `reports/demo.json` reproduces byte for byte with the same fixture inputs. `reports/validation.json` additionally records the local Python version, architecture and OS. The GitHub workflow prepares wheels first and runs verification inside a container with networking disabled.

Security checks run Ruff’s security rules, dependency compatibility, a release-specific PyPI advisory snapshot for every locked dependency and an offline secret scan. The snapshot date limits advisory coverage. To refresh from PyPI, run `.venv/bin/python scripts/audit.py --refresh` with network access, review the register, and rerun the checks. Updating a lock entry requires refreshing the register. A hit or a missing entry fails the check.

## Optional authorized Kite preview

1. Confirm the user’s consent, Kite access, segment entitlement, verified NFO contracts, rate budget and data permissions. Use your normal broker login and token issuance procedure.
2. Supply a private local JSON snapshot following the `Market` schema in `src/fo_margin/domain.py`. Use mode `live_read_only`, the true source, effective date, verified broker symbols, lot units, valid expiries and current observed/ingested UTC timestamps. Publish updates to the path atomically. The service reloads it for each request. The model and ranking run only on fixtures.
3. Set `TRADING_MODE=live_read_only`, `KITE_PREVIEW_AUTHORIZED=yes`, `MARGIN_MARKET_FILE`, `KITE_API_KEY` and `KITE_ACCESS_TOKEN` in the process environment. The sample environment file documents the names. The app does not automatically load dotenv files. Keep private inputs outside the project.
4. Start `make serve` with one local worker. Submit a flat-account request with IDs from that snapshot. The integration accepts only HTTPS POST to the fixed Kite basket calculation path, rejects redirects and caps response bodies at 64 KiB. It uses a three-second socket timeout, with at most one retry on transport errors and a one-second delay. Permission, malformed, non-success and rate-limit responses end the attempt. Stop the server and clear the credential environment to leave live mode.

## Diagnosis and recovery

- **INVALID_INPUT / INVALID_LOT**. Check schema version, allowed fields and units. Use positive integer quantities divisible by the instrument’s lot size. Monetary fields in local contracts use paise.
- **UNSUPPORTED_CAPABILITY**. Check the contract ID, account mode, and, for the private snapshot, the verified broker mapping. Only a flat starting account and mapped index options are supported.
- **STALE_INPUT**. Check source observation, ingestion and IST effective date. Expired and expiry-day contracts are excluded. A stale preview book can coexist with a healthy model. Refresh the affected source.
- **SOURCE_UNAVAILABLE**. In fixtures, check the market snapshot ID and exact submitted leg order in the gateway book. In live mode, verify service availability. A null requirement supplies no basis for ranking a source.
- **PERMISSION_DENIED / RATE_LIMITED**. Verify consent, entitlement and session validity, or wait for the service and broker rate window. There is no fallback across modes.
- **Partial results**. Read the quote error code and `coverage`. Use the evidence rows to see which orderings have a recorded observation. The service emits JSON request logs with random correlation IDs, duration and outcome. Logs omit request bodies, tokens and broker errors. Health counters reset on restart.

To reset a fixture run, discard the generated `reports/` directory and rerun `make report`. Restore the distributed fixture files to recover the original replay. The service writes no live account state. Delete private mapping files, local environment files, exported responses and any privately retained logs under the operator’s retention terms. A fresh process clears in-memory telemetry.
