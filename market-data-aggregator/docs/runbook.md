# Runbook

## Build and verify

From the project directory, run `make ci` with Go 1.27.4, Make and Python 3. The Makefile prefers a project-local installation at `.local/go` when present. The pinned compiler and fixtures suffice for offline execution. GitHub Actions provisions the compiler before verification. Dependencies, generated outputs and Go caches stay inside the project directory. `make lint`, `make security`, `make test` and `make integration-test` can also run independently.

`TRADING_MODE` defaults to `fixture`. Any other supplied value fails closed. The CLI ignores broker credentials and takes its generated inputs exclusively from the embedded v1 bundle. Edit `scripts/generate.py` and run `python3 scripts/generate.py` to regenerate the samples reproducibly.

## Diagnose a replay

Run `make demo` and inspect the JSON. Each source reports connection attempts, subscription batches, expected and covered instruments, enqueued and applied events, drops and errors. Recent rejections include a correlation ID, source, replay time and error code. Raw messages and handles never enter the diagnostics.

- For `permission_denied`, check the execution mode, issued fixture reference, consumer, broker, scope, expiry and requested key.
- For `unsupported_capability`, check the requested product, cash segment and packet type. For `invalid_input`, inspect the generator, frame length, price precision and configuration version.
- For `unknown_instrument`, check the exchange-qualified key and the effective mapping dates in IST.
- For `source_unavailable`, inspect the generation and open-attempt count. After the retry budget is exhausted, a subsequent generation can open a fresh session. Other connected sources continue.
- For `queue_full`, compare the queue high-water mark with configured capacity and the drain schedule. For `stale_input`, compare observation age with receipt age. Both clocks appear on the snapshot.

A successfully completed degraded demo exits zero. A fatal configuration, cancellation or output error exits nonzero with a redacted JSON status on stderr. `make stream` emits four accepted normalized events for a private consumer.

## Baseline and recovery

`make report` measures two passes of 4,096 valid frames on the normal decode/normalize/monitor path. Each pass selects the source with PCG seeds 24 and 1, advances virtual time by 1 ms per frame, and uses capacity two. Draining every frame accepted all 4,096. Draining every eight accepted 1,024 and reported 3,072 drops. These counts and rerun digest equality are the load regression targets. The saved example records Go version, architecture, OS, nanoseconds and frames per second. Wall-clock throughput varies by machine and load. [Measured fixture baseline](../examples/validation.json)

The runtime TTL is 60 seconds of simulated receive time. Exiting the process releases all private in-memory snapshots and diagnostics. The synthetic export in `out/validation.json` persists until deleted. Delete that file to erase an export. A new `make report` reconstructs it from the fixtures and replaces it atomically with mode 0600. A process killed during export may leave a private `.mda-report-*` temporary file in the output directory, which can be deleted. Redirected stdout belongs to the calling consumer. Removing `.cache/` resets build artifacts. The tracked example and input fixtures are synthetic reference material.

## Offline scans

The security gate enumerates Go modules and imports, disallows third-party modules and network packages in the executable, checks the Go 1.27 release against the dated official vulnerability index projection, and scans project files for common credential signatures. The projection covers published standard-library and toolchain fixes in the pinned release series. The gate does not check package reachability. When upgrading Go, regenerate the projection from the official modules index and review the release series, checked date, compressed-index SHA-256 and each fix. Secret scanning reports file paths only. [Go vulnerability database](https://go.dev/doc/security/vuln/database)
