# Architecture and contracts

The launcher selects one trusted principal and one execution mode per stdio process. Requests contain namespaced account aliases and an optional freshness limit. Model arguments cannot set identity, change grants, select credentials, supply URLs or invoke arbitrary upstream tools. The design assumes the operator controls the process environment and its client.

The MCP SDK handles initialization, capability discovery, JSON-RPC framing, ping and cancellation. The tool list intersects a fixed four-tool registry with current grants. A versioned query accepts one to eight distinct accounts. The service checks every requested account before any read, limits admission to 16 concurrent calls, then reads accounts concurrently in request order. Each source has a four-second budget capped by grant expiry. The service rechecks grants before returning data. Expired, missing, future and revoked grants cannot authorize disclosure.

## Version-one boundaries

- `ToolCapability` derives stable tool names from a closed view enum. The input and output JSON Schemas are published through MCP discovery.
- `ConsentGrant` binds a stable grant ID, principal, account, tool views and half-open UTC validity interval. Fixture grants and provider snapshots are versioned independently. The process identity is supplied by the launcher.
- A provider implements `read(account, view) → Snapshot`. The fixture format represents the normalized upstream trading-gateway boundary. The Kite adapter separately maps the official equity margin response to `Funds`. The instrument IDs follow the instrument master's symbol-based cash key. Public account aliases are local to this facade. An auth gateway integration would bind them to its scoped handles inside the server.
- `BrokerResult` carries source, scope, view, mode, source time, observation time, ingestion time, effective Indian calendar date and coverage. `(scope, view, source, as_of)` identifies a dated snapshot. A random correlation ID identifies one request. The gateway keeps exact INR decimal strings and whole-share quantities, including signed net positions. Unknown fields are nullable. An empty successful position list means the provider reported no positions.
- Each view projects only its defined public fields. Provider annotations and tool descriptions are discarded. Values in selected fields must meet the contract, including an exchange-qualified instrument ID. Invalid values or a mismatched account/view invalidate the source. A provider cannot add to the dispatch registry.
- An invalid query, unknown tool or missing grant generates a redacted MCP tool error. An authorized read that times out, fails validation, exceeds the requested age, or lacks a capability returns a labeled per-source error and empty rows. Successful siblings remain available. Clients should inspect the top-level partial flag even when the MCP transport call succeeds.

Operational counters and grants live in process memory. A restarted fixture process rereads the same inputs. This avoids persisting tokens, account snapshots or a database for the offline slice. The only credentialed transport route reads equity funds.
