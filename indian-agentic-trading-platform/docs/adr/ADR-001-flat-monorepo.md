# ADR-001 — Flat monorepo; the flagship is a sibling, not a 31st engine

**Status:** accepted

## Decision
The flagship lives in `indian-agentic-trading-platform/` next to the 30 existing project directories. It contains contracts, adapters, orchestration, a coordinator, a UI and tests. It contains no second matcher, OMS, fee engine, router, risk engine or research engine: every such capability is obtained by calling the sibling component through an adapter.

## Consequences
- Sibling sources are read-only inputs. `make setup` builds them into `.build/` inside the flagship; nothing is written into a sibling directory, so every standalone quickstart keeps working.
- The sibling root is `..` by default and can be overridden with `TRADING_INDIA_ROOT`. No runtime code imports a sibling by relative path; adapters execute built artefacts recorded in `.build/components.json`.
- `component-lock.json` pins the source revision and per-component tree hash; setup refuses to build a tree that does not match the lock.
