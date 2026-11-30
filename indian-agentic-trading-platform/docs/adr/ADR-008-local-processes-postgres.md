# ADR-008 — Local processes and PostgreSQL first

**Status:** accepted

## Decision
The MVP runs as a handful of local processes plus one PostgreSQL instance holding flagship-owned transactional state. No Kafka/Redpanda, ClickHouse, Kubernetes or vector database is introduced until a measured bottleneck justifies it.

## Consequences
- Approval consumption, reservations and the outbox share one PostgreSQL transaction (see ADR-006).
- Sibling components that are CLI/report tools are invoked as bounded subprocesses rather than turned into services.
- Ports come from `configs/ports.json`; private services bind to 127.0.0.1 and only the BFF is exposed.
