# ADR-005 — Canonical versioned contracts; translate at the boundary

**Status:** accepted

## Decision
`contracts/schemas/` defines the canonical `platform.*/v1` documents (JSON Schema 2020-12, `additionalProperties: false`). Sibling components keep their native schemas. Each adapter translates native <-> canonical at its boundary and records the native schema version it was written against.

## Consequences
- No flag-day rewrite of 30 projects.
- An adapter rejects a native payload whose schema version it was not written for instead of guessing.
- Money is integer paise or a fixed-scale decimal string. Validation first canonicalises the document, so `100.00` (a float literal that JSON Schema would call an integer) is rejected.
- Unknown values are `null`. Schemas forbid zero where a positive price is required, so a missing ask cannot be encoded as 0.
