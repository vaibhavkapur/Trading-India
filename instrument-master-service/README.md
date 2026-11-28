# NSE–BSE Instrument Master Service

Resolve a broker token or exchange listing on a specific Indian market date. The Go service keeps immutable fixture snapshots in a local journal or PostgreSQL. A bare symbol can return several candidates. A token can identify different instruments on different dates.

```text
Four synthetic CSV/JSON files + checksummed manifest
                ↓
Parse → validate contract units and identity → review diff → append snapshot
                                                                  ↓
                                               Read-only v1 REST API
```

## Quickstart

Run these commands from this directory. Use Go 1.27.4, Python 3.9+, Make and a C compiler for the Go race detector. There are zero external Go modules or Python packages. With another Go installation, cache the pinned compiler once using `GOTOOLCHAIN=go1.27.4 go version`. The Make targets run offline after provisioning.

```sh
make setup
make demo      # two snapshots in a temporary journal, including failure cases
make ci        # format, vet, tests, race checks, offline scans and JSON report
make seed      # persist both fixtures for local API queries
make serve     # http://127.0.0.1:8080
```

From a second terminal, query the same token on either side of its reassignment.

```sh
curl -s 'http://127.0.0.1:8080/v1/mappings?broker=zerodha&token=77&as_of=2026-11-26'
curl -s 'http://127.0.0.1:8080/v1/mappings?broker=zerodha&token=77&as_of=2026-11-27'
```

The first response identifies `OLDFIX` and ends its mapping at the exclusive date `2026-11-27`. The second identifies `NEWFIX` and starts its mapping on that date. Omitting `as_of` uses today's date in Asia/Kolkata. The response includes the effective date of the source snapshot used.

## API

- `GET /v1/instruments?symbol=LOTUSFIX` returns HTTP 409 and both BSE and NSE candidates. Add `exchange=NSE` to select the NSE listing. The endpoint also accepts a canonical `id` and optional `series`, `segment` and `broker` filters.
- `GET /v1/mappings?broker=zerodha&token=77` resolves a broker token. Query `/v1/mappings?id=im1:NSE:CASH:EQ:isin-IN0000000029` for the reverse direction. Add `broker=groww` to select one provider.
- Both lookups accept `as_of=YYYY-MM-DD`. Successful results contain `schema_version`, `mode`, `as_of`, `effective_date`, `revision`, `ingested_at`, `candidates` and `mappings`. Each mapping includes its half-open interval and source provenance. An open end is JSON `null`. Optional unknown or inapplicable instrument fields are omitted.
- `GET /v1/capabilities` lists fixture formats and supported segments. Use `?broker=dhan` to inspect one adapter. `GET /health` reports readiness, per-source coverage and age. `GET /v1/metrics` returns process-local request counts by outcome and total processing time.

For a socket-free request, run `.local/imaster request '/v1/instruments?symbol=LOTUSFIX'` after seeding. It returns the HTTP status and body from the same handler used by the server.

## Scope and evidence

The fixture adapters cover NSE/BSE cash equities in Zerodha, Groww, Upstox and Dhan file shapes. Groww and Zerodha also cover a synthetic NSE index future and call/put contracts on `FIXINDEX`. The fixtures exercise a dated ticker change, updated tick size, delisting, reused token, expiry and ambiguity. Broker connections, account entitlements and production file compatibility are unverified. Exchange calendars and multi-instrument corporate-action lineage remain future work.

`make report` writes `.local/report.json` with exact scenario results, revision hashes, assumptions, and a measured 10,000-lookup workload. `make postgres-test` repeats the scenarios against an isolated PostgreSQL 16 container using a preloaded image.

[Example validation report](examples/validation.json) · [Architecture and contracts](docs/architecture.md) · [Operations and refresh design](docs/runbook.md) · [Fixture assumptions and source checks](docs/assumptions.md)
