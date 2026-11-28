# Assumptions, checks and limits

This records what was decided without confirmation, what was actually checked and when, and what remains unverified. The stack, contracts and scope in `plan.md` are design recommendations, not confirmed requirements; where this build chose among them, the choice is listed here.

## Not verified

Read this section first. None of the following has been tested or confirmed.

| Item | State |
| --- | --- |
| Any broker, exchange, sandbox or market-data endpoint | **Unverified. No broker tests were performed.** The build contains no broker client, no broker host and no broker credential handling. |
| `paper`, `sandbox`, `live_read_only` modes | Not built. Both services refuse to start in them. |
| LLM planner against a real model | Unverified. Tested only with scripted HTTP responses. Whether a given provider honours the `json_schema` response format this code sends is unknown. |
| Session hours, holiday list | Placeholders (`session.verified: false` in `config/policy.v1.json`). 09:15–15:30 IST on weekdays is what this prototype assumes; the single holiday is a fixture. |
| Regulatory model | Placeholder (`compliance.verified: false`). See [regulatory sources](#regulatory-sources). |
| Fee schedule | Invented (`synthetic: true` in `config/fees.synthetic.v1.json`). The component names resemble real charge types; the rates are not statutory, exchange or broker rates. |
| Tick sizes, lot sizes, circuit bands, product rules | Fixture values chosen to exercise the checks. Not taken from an exchange. |
| Dependency vulnerability audits | Run once by hand on 28 November 2026, not by `make report`. **govulncheck reports six open findings in the Go toolchain used here.** See [dependency audits](#dependency-audits). |
| Platforms | Built and run on one macOS arm64 machine. Linux, Windows and other toolchain versions are untested. |
| Clean-checkout reproduction | Approximated, because the workspace is not a git repository. See [clean copy](#clean-copy). Not tried on a second machine. |

## Decisions made without confirmation

- **One vertical slice.** A single cash-equity limit order per request, NSE or BSE, CNC or MIS, DAY validity, no short selling. Market orders, modification, cancellation, derivatives and multi-order requests are refused.
- **Go for the gate, Python for the agent, React for the console**, following the plan's target stack. The gate uses only the Go standard library.
- **Shared-secret bearer tokens and an HMAC approval token.** Enough to separate three roles on loopback. Not an identity system: there is one account and one owner, no login, no rotation.
- **File-backed state.** A JSON state file and an append-only JSON-lines log, written with fsync and atomic rename. One gate process; no database, no replication.
- **Rule-based planner by default.** Deterministic, so the demo and CI need no model. It understands a narrow set of phrasings on purpose and asks rather than guesses.
- **Limit price defaults to the touch** (ask for a buy, bid for a sell) when the user gives none, and the proposal says so (`price_basis`).
- **A rupee amount buys the largest whole lot count it covers, before charges.** It never rounds up.
- **Rate caps of 1 order per second and 10 per minute** are this project's own conservative numbers. They are not a regulatory threshold.
- **Limits** (₹2,00,000 per order, ₹5,00,000 per day, ₹3,00,000 per position, 5,000 shares, 300 bps from market, 50 bps drift, 5 s quote age, 300 s proposal and 120 s approval lifetimes) are arbitrary fixture values sized to the synthetic portfolio.

## Foundations and licensing

Checked on 28 November 2026 against `https://github.com/vaibhavkapur/Trading-Software`, branch `main` at commit `43b743c0e461fb93f512ba4d56e4aba695cc7f42`. <!-- a public git commit id; pragma: allowlist secret -->

| Foundation | What was found | Licence found |
| --- | --- | --- |
| `projects/01-agentic-trading-platform` | Python 3.12, FastAPI, Pydantic v2, SQLite, optional Claude planner, package `atp`, paper simulator, USD examples | **None.** No `LICENSE`, `LICENSE.md` or `COPYING` in the project directory or at the repository root |
| `projects/15-agentic-trading-guardrails` | Go 1.24+, Ed25519 JWT/JWKS, policy as code, one-use approvals, hash-chained audit | MIT, "Copyright (c) 2026 Agentic Trading Guardrails Contributors" |

**No source file from either project was copied, vendored or imported.** The first has no licence, so reuse was not an option without the owner's permission. The plan prefers an adapter or shared package over duplication; neither project publishes a package to depend on, and wrapping an unlicensed codebase would still be reuse. The ideas the plan itself asks for (a planner behind a schema, policy as code, one-use approvals, a hash-chained log) were implemented independently here. If the owner licenses the first project, replacing this planner or gate with adapters over those projects is an open option; it has not been evaluated.

Nothing belonging to SAAT was used, and nothing about SAAT's infrastructure was inferred or assumed.

Third-party dependencies are pinned in `uv.lock`, `web/package-lock.json` and `gate/go.mod` (which has none). Their licences were not individually reviewed.

## Prerequisite projects

The plan lists four prerequisites: the multi-broker MCP gateway, the multi-broker trading gateway, the SEBI retail algo compliance engine and the cross-broker portfolio risk engine. It says to use versioned fixture contracts until they exist.

This build uses fixture contracts for all four roles: the read-only tool surface (`/sandbox/v1/*`), the order venue, the compliance checks and the portfolio and risk checks are all inside the gate. Directories for those four projects exist alongside this one in the workspace, with files dated 28 November 2026. They were not read, run or depended on, and no claim is made that these contracts are compatible with theirs. Writing adapters to them is planned work.

## Regulatory sources

`config/policy.v1.json` cites three URLs from the shared reference list:

- SEBI circular of 4 February 2025 on safer participation of retail investors in algorithmic trading
- SEBI circular of September 2025 extending its implementation timeline
- NSE page on algorithm trading and decision-support tools

On 28 November 2026 each URL returned HTTP 200 with a page title matching its description. **Their content was not reviewed, and no rule in the policy is derived from them.** The policy models the kinds of control such a regime involves (human approval, an identified agent, rate caps, a kill switch, an audit trail) with this project's own values. It is not a compliance implementation and makes no claim about what any regulation requires. Before any non-fixture use, the current circulars, exchange rules and the chosen broker's API terms would have to be read and the policy rebuilt from them.

The broker documentation links in the shared reference list were not opened; no broker integration was attempted.

## Data

- All instruments, prices, holdings and identifiers in `fixtures/` are invented. Symbols use made-up names (`MERUBANK`, `NILAINFO`, ...). ISINs are made up in the real format with deliberately invalid check digits; they were not checked against any registry.
- No licensed market data, real account data, broker response or credential is in the repository. `make secrets` scans for credential-shaped strings by pattern; it cannot prove their absence.
- The fixture clock starts at 2026-11-27T05:00:00Z. Results that depend on time (session open, expiry) are relative to that clock, not to the real one.

## Known limits of the controls

These are properties of the design as built, not defects found in testing.

- **The approval token's MAC does not cover the approval's status.** "Consumed" and "revoked" are gate state. One-use relies on the state file and the durable write before dispatch, not on the token.
- **One gate process.** Two gates sharing a data directory are not supported, and nothing prevents starting them.
- **`NOT_PLACED` after an ambiguous write is definitive only for the fixture venue**, which is synchronous. A real venue can accept an order after a client timeout; reconciliation there needs a venue-specific rule and this code does not have one.
- **Health reports "no break detected".** `/healthz` does not re-read the audit log; `/v1/audit/verify` does.
- **The audit log is tamper-evident, not tamper-proof.** Someone who can rewrite both the log and the state file can produce a consistent pair. There is no external anchor.
- **Audit payloads keep the user's request as typed.** Keys that look like credentials are redacted; free text is not inspected.
- **Fields outside the terms hash are display-only**, notably the instrument name, the bid and ask, and the price basis. The hash covers the instrument key, symbol and ISIN. The name is not hashed, but the gate denies a proposal whose name differs from its own instrument record (`INSTRUMENT_MATCHES_MASTER`), so the name the owner reads is one the gate has confirmed. The other display-only fields are not checked.
- **The console recomputes the terms hash but not the evidence digest.** It trusts the gate's check of the evidence.
- **The console proxy is a local development tool** running inside the Vite dev server. It is not a deployable front end.
- **Grounding compares the planner's draft with a narrow reading of the text.** A request phrased outside what that reading understands gets a clarification or a refusal, including some a person would find clear.
- **Prompt-injection evaluation is a fixed set of cases.** Passing it shows those cases are handled, not that the planner cannot be manipulated. The structural controls (no write tool, transport allowlist, scoped credential, gate checks) are what the design relies on.
- **The secret scan is pattern matching** over tracked file types. The mutation check covers a chosen list of controls, not every line.
- **Agent summaries give expiry in UTC; the console shows IST.**

## Environment

- Toolchain used: Go 1.27.1, Python 3.12.16, Node 20.20.2, on macOS (darwin 25.5.0, arm64).
- Python's editable install relies on a `.pth` file that macOS can flag as hidden under a dot-directory, in which case Python 3.12 skips it. The Makefile sets `PYTHONPATH=src` so no target depends on it.
- If `uv` is not installed, `make setup` installs it under `.tooling/` in the project and nowhere else.
- The workspace was not a git repository, so the validation report identifies the tree by a content digest instead of a commit.

## Dependency audits

Run on 28 November 2026 with the three tools `make security` uses. They query public vulnerability databases, so the result is a snapshot of that day.

| Tool | Scope | Result |
| --- | --- | --- |
| pip-audit | Every package pinned in `uv.lock` | No known vulnerabilities |
| npm audit | `web/package-lock.json`, level high and above | 0 vulnerabilities |
| govulncheck | The gate, which has no third-party modules | **6 findings, all in the Go standard library of go1.27.1** |

The six are in `net/http` and its HTTP/2 server: GO-2026-6603, GO-2026-6611, GO-2026-6612, GO-2026-6613, GO-2026-6617 (fixed in go1.27.2) and GO-2026-6859 (fixed in go1.27.4). They are server crashes, resource exhaustion and a connection desynchronisation, reachable through the gate's HTTP server.

**They are not fixed here.** The fix is to build the gate with Go 1.27.4 or later, which means upgrading the installed toolchain; that was left to the owner of the machine. Until then `make security` fails at the govulncheck step. The gate listens on loopback by default and serves only fixture data, which limits exposure but does not remove the findings. Do not bind this build to a network interface.

`make security` itself was not run as one command: inside the sandbox this work ran in, pip-audit and Go could not write to their default cache directories, so each tool was run separately with a temporary cache. The commands and arguments were otherwise those in the Makefile.

## Clean copy

On 28 November 2026 the project was copied to a temporary directory without anything `.gitignore` excludes (no `.venv`, `.tooling`, `node_modules`, `bin`, `data` or caches) and without `reports/`. In that copy `make setup`, `make demo` (38 of 38 steps) and `make report` (11 of 11 checks) all passed. This was on the same machine, with the same Go, Node and package caches available, so it shows the tree is self-contained, not that it builds everywhere.

## Performance

Numbers in `reports/perf-report.json` come from one machine, loopback HTTP, a frozen fixture clock, a simulated venue and the workload described in that file. The workload has no random inputs, so there is no seed. They are observations and say nothing about behaviour with a real broker in the path.

Baseline, 28 November 2026, on the machine in [environment](#environment), p95 over three runs: clarification 20–21 ms, proposal 68 ms, approval 26–29 ms, execution 56–60 ms, audit reconstruction 10–11 ms, quote and instrument reads under 0.3 ms.

The p95 targets in the report (60, 200, 90, 180, 35, 1 and 1 ms in the same order) are about three times that baseline. They are regression guides for this fixture workload on comparable hardware, not service levels. `make bench` reports a miss and does not fail on one.
