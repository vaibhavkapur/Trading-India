-- PostgreSQL schema for Indian Smart Order Router (sor.v1)
-- Stores redacted route decisions, durable execution intent journal, and rate-limit windows.
-- Monetary columns use BIGINT in exact Indian paise (1 INR = 100 paise).
-- Timestamps are persisted in UTC (TIMESTAMPTZ); presentation converts to Asia/Kolkata.

CREATE TABLE IF NOT EXISTS sor_route_decisions (
    decision_id         TEXT PRIMARY KEY,
    schema_version      TEXT NOT NULL,
    request_id          TEXT NOT NULL,
    correlation_id      TEXT NOT NULL,
    client_order_id     TEXT NOT NULL,
    execution_mode      TEXT NOT NULL CHECK (execution_mode IN ('fixture', 'paper', 'sandbox', 'live_read_only')),
    status              TEXT NOT NULL CHECK (status IN ('ROUTED', 'NO_ROUTE', 'REJECTED')),
    error_code          TEXT,
    instrument_symbol   TEXT NOT NULL,
    segment             TEXT NOT NULL,
    selected_broker     TEXT,
    selected_venue      TEXT,
    selected_alias      TEXT,
    selected_score_bps  BIGINT,
    estimated_cost_paise BIGINT,
    decided_at_utc      TIMESTAMPTZ NOT NULL,
    payload_json        JSONB NOT NULL,
    created_at_utc      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_sor_route_decisions_client_order
    ON sor_route_decisions (client_order_id);

CREATE INDEX IF NOT EXISTS idx_sor_route_decisions_decided_at
    ON sor_route_decisions (decided_at_utc);

CREATE TABLE IF NOT EXISTS sor_dispatch_journal (
    client_order_id     TEXT PRIMARY KEY,
    decision_id         TEXT NOT NULL REFERENCES sor_route_decisions (decision_id),
    correlation_id      TEXT NOT NULL,
    execution_mode      TEXT NOT NULL,
    broker              TEXT NOT NULL,
    venue               TEXT NOT NULL,
    account_alias       TEXT NOT NULL,
    state               TEXT NOT NULL CHECK (state IN (
                            'PENDING_DISPATCH',
                            'ACCEPTED_OPEN',
                            'ACCEPTED_FILLED',
                            'REJECTED_PRE_SUBMIT',
                            'UNKNOWN_PENDING_RECONCILIATION',
                            'RECONCILED_CONFIRMED',
                            'RECONCILED_ABSENT'
                        )),
    broker_order_id     TEXT,
    attempt_count       INTEGER NOT NULL DEFAULT 1,
    ambiguous_locked    BOOLEAN NOT NULL DEFAULT FALSE,
    last_error_code     TEXT,
    updated_at_utc      TIMESTAMPTZ NOT NULL,
    payload_json        JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS sor_rate_limit_windows (
    scope_type          TEXT NOT NULL CHECK (scope_type IN ('ACCOUNT', 'BROKER', 'ENTITY_GLOBAL')),
    scope_key           TEXT NOT NULL,
    window_start_utc    TIMESTAMPTZ NOT NULL,
    window_seconds      INTEGER NOT NULL,
    request_count       INTEGER NOT NULL DEFAULT 0,
    max_requests        INTEGER NOT NULL,
    PRIMARY KEY (scope_type, scope_key, window_start_utc)
);
