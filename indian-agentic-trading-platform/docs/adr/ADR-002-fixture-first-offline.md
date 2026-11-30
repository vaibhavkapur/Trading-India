# ADR-002 — Fixture-first, local-first, offline CI; no live execution

**Status:** accepted

## Decision
`TRADING_MODE` defaults to `fixture`. This release activates `fixture` and `paper` only. `live_read_only` and `sandbox` are defined values (so records carrying them can be rejected precisely) but a process refuses to start in them. There is no `live` value: `internal/mode` cannot represent it and rejects the string.

## Consequences
- All outbound HTTP goes through `mode.EgressPolicy`, a deny-by-default host/method/path allowlist. In fixture and paper mode it refuses every non-loopback host even if a rule is added.
- CI, demos and tests need no broker or LLM network access. Dependency download happens only in `make setup`.
- No real broker order endpoint, adapter or credential field exists anywhere in the flagship.
