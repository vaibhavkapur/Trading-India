# ADR-007 — Provenance, effective dates, data rights and deterministic replay are mandatory

**Status:** accepted

## Decision
Every event carries mode, scenario, source component, native schema, data-rights label, separate source and receive times, and a correlation id. Every instrument, grant, fee schedule and policy is effective-dated. The shared scenario `india-demo-v1` freezes ids, seed, virtual clock and configuration; its manifest hash is part of every test report.

## Consequences
- Research adapters enforce publication time <= as-of.
- The fixture clock is virtual: quote freshness, proposal expiry and grant expiry are evaluated against scenario time, so a replay produces the same economic results.
- Golden results are test expectations derived from running the pinned components; they are never hand-written measurements.
