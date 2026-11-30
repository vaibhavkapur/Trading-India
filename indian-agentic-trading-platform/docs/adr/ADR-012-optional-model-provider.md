# ADR-012 — The optional model provider is a parser's assistant, never an authority

**Status:** accepted (refines ADR-009)

## Decision
`orchestrator_service/provider.py` defines the provider interface: `suggest(text) -> str`. When one is configured the agent asks it, once per turn, how to read the user's message as an order. Its answer is untrusted text and passes three gates before it influences anything:

1. **Strict parse.** Exactly one small JSON object, a closed set of fields, enumerated values, integers only. An unknown field, a float, a duplicate key or any extra text rejects the whole answer.
2. **Grounding.** Every value in the answer (symbol, venue, broker, side, quantity, limit price) must appear literally in the user's own text. A model cannot change a quantity, pick a different account or compute a price.
3. **Deterministic planning.** What survives is rendered into one canonical sentence and given to the same rule planner that handles typed text. The live-execution and unsupported-feature guards run on the user's text before the provider is asked.

Unavailable or rejected means the turn continues on the user's original text with the deterministic planner, and the reply says so. The provider receives the user's message only: no holdings, balances, quotes, filings or tool output.

## What exists
Only the offline `recorded` provider, which replays hand-written answers from `fixtures/model/recorded-v1.json` (several deliberately bad). **No language model is called by this project**, and none was evaluated. Any other `IATP_LLM_PROVIDER` value makes the orchestrator refuse to start. A network provider would additionally need explicit consent, redaction and an egress allowlist entry; none of that is built.

## Evidence
`orchestrator/tests/test_provider.py`; `make eval` model-path section and gate G5 (a bad or missing answer leaves the outcome exactly what the deterministic planner alone produces).
