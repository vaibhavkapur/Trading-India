-- Indian Trading Terminal (Project 06/30) — PostgreSQL schema migration v1
-- Monetary fields are persisted in exact integer paise inside versioned v1 JSONB payloads.
-- Timestamps are stored in UTC (TIMESTAMPTZ); presentation uses Asia/Kolkata.

CREATE TABLE IF NOT EXISTS terminal_risk_previews (
    preview_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    ticket_hash TEXT NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS terminal_approval_receipts (
    receipt_id TEXT PRIMARY KEY,
    preview_id TEXT NOT NULL REFERENCES terminal_risk_previews(preview_id) ON DELETE RESTRICT,
    account_id TEXT NOT NULL,
    ticket_hash TEXT NOT NULL,
    preview_digest TEXT NOT NULL,
    used BOOLEAN NOT NULL DEFAULT FALSE,
    payload JSONB NOT NULL,
    approved_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS terminal_blotter_orders (
    order_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    receipt_id TEXT NOT NULL REFERENCES terminal_approval_receipts(receipt_id) ON DELETE RESTRICT,
    status TEXT NOT NULL,
    execution_mode TEXT NOT NULL CHECK (execution_mode IN ('fixture', 'paper', 'sandbox')),
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_terminal_orders_account
    ON terminal_blotter_orders (account_id, created_at DESC);

CREATE TABLE IF NOT EXISTS terminal_audit_events (
    sequence BIGSERIAL PRIMARY KEY,
    event_id TEXT NOT NULL UNIQUE,
    account_id TEXT NOT NULL,
    account_ref TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    action TEXT NOT NULL,
    outcome TEXT NOT NULL,
    error_code TEXT NOT NULL DEFAULT '',
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_terminal_audit_account
    ON terminal_audit_events (account_id, sequence DESC);
