# Local runbook

## Setup and demo

Use Python 3.9+ and Make. From the project directory run `make setup demo report`. Open `build/dashboard.html` in a browser, or run `make serve` and open `http://127.0.0.1:8765/`. Override the port with `make serve PORT=8877`. All browser assets are embedded. `.env.example` lists the supported default; the CLI reads exported environment variables. Any explicit mode other than `fixture` fails before loading the source.

Use `make test integration-test security` for the dependency-free checks. For the full gate, provision Ruff once using `make setup-tools` (or point `RUFF` at the pinned binary), then run `make ci`. An offline wheelhouse also works with `PIP_NO_INDEX=1 PIP_FIND_LINKS=/path/to/wheels make setup-tools`. The repository CI provisions tools, then runs the verification target with external networking disabled. The dependency gate checks the empty runtime lock and application imports, Ruff checks security patterns, and the credential scan covers project text. These checks do not audit the OS or browser.

## Operating the replay

1. In the 1 December expiry, select the 24,500 call. Inspect the bid/ask, historical lot, model IV and vendor IV. The payoff value table includes the strike and breakeven.
2. Select **Quality** to see the 90-second-old 24,300 put quote and the missing bid on the 24,400 put. Select the expired 24 November series to see suppressed pricing. Quality alerts at the bottom navigate across expiries.
3. Inspect `/health` for source coverage and the oldest observed age. The replay clock is fixed. Logs contain generated request IDs and diagnostics for completed requests. Match a response’s `X-Correlation-Id` header to stderr. Restarting clears request counters.
4. Use `make report` to regenerate `reports/validation.json`. In the report, each parity discrepancy includes the bid/ask interval and residual. The ATM term structure and private quality alerts use the same snapshot as the dashboard.

## Failure diagnosis, deletion and recovery

| Symptom | Action |
|---|---|
| `permission_denied` at startup | Unset `TRADING_MODE` or export `TRADING_MODE=fixture`. |
| `source_unavailable` or `invalid_input` | Restore the committed fixture or regenerate it from the project directory with `PYTHONPATH=src python3 scripts/generate_fixture.py`. The generator replaces only the synthetic chain fixture. |
| Missing IV or OI change | Inspect the row’s quality flags, model status, OI status, units and clocks. Retain null for unknown inputs. |
| `unavailable_premium` on the payoff route | Choose a contract with a valid current model and midpoint. |
| Port already in use | Choose another `PORT` or stop the previous local service with Ctrl-C. |
| Missing Ruff | Install the pinned development tool once, or specify a preprovisioned `RUFF` path. The demo and numerical tests use the standard library. |

For a local reset stop the process. Generated outputs are `build/dashboard.html` and `reports/validation.json`; they may be deleted and recreated from fixtures. To discard development tools or caches, remove the project-local `.venv` and `.ruff_cache` folders. No database, user account, credentials or external alert sink is involved.

