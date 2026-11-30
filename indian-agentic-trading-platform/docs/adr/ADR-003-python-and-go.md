# ADR-003 — Go for transaction-critical coordination, Python for agent and analytics adapters

**Status:** accepted

## Decision
The BFF and the execution coordinator (preview, approval, reservation, OMS hand-off, fill application, ledger projection) are Go. The planner bridge, research/analytics adapters and the bounded research worker are Python, because the components they wrap are Python.

## Consequences
- Financial arithmetic exists once, in `internal/money` (integer paise, 10^-4 INR fixed point, named rounding). Python code never computes notional, fees or ledger amounts; it passes integers and decimal strings through.
- The two languages share `platform.canon/v1` hashing, verified against common test vectors.
- Sibling components keep their own toolchain pins; each gets an isolated environment under `.build/`.
