# ADR-010 — Paper, real read-only and sandbox evidence live in separate namespaces

**Status:** accepted

## Decision
Mode is an immutable tag on every record and a property of each store. A process started in one mode rejects records tagged with another (`mode.Check`). Listing ids, account refs and ids carry the namespace of the mode that created them.

## Consequences
- Real holdings or cash can never seed a paper balance: the paper ledger only accepts postings whose lineage is a paper/fixture fill or the scenario's opening balances.
- Each mode gets its own database name, secrets and transport allowlist.
