# ADR-009 — LLMs produce typed proposals and explanations, never permissions or arithmetic

**Status:** accepted

## Decision
The default planner is deterministic and offline. An optional LLM provider may sit behind the same planner interface, but its output is untrusted data: it must validate as `TradeIntent/v1`, it cannot call a write tool (none is registered), and it never computes money. Retrieved filings, MCP responses and model output are all handled as evidence, never as instructions.

## Consequences
- The agent tool registry is a closed allowlist of read tools with schemas, scopes and timeouts. There is no generic HTTP, shell, SQL or order tool.
- Approval is a separate authenticated BFF action by the account owner; there is no chat path to it.
- External model calls are opt-in and absent from the default build. The provider interface and its gates are described in ADR-012; the only provider that exists is an offline one.
