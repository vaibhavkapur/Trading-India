-- Indian Paper Trading Platform — Reference PostgreSQL Schema (v1)
-- Monetary values are stored as exact integer paise (BIGINT, 1 INR = 100 paise).
-- All timestamps are persisted in UTC (TIMESTAMPTZ).

CREATE TABLE IF NOT EXISTS paper_accounts (
    account_id           TEXT PRIMARY KEY,
    schema_version       TEXT NOT NULL,
    name                 TEXT NOT NULL,
    mode                 TEXT NOT NULL CHECK (mode IN ('fixture', 'paper', 'live_read_only')),
    base_currency        TEXT NOT NULL CHECK (base_currency = 'INR'),
    initial_cash_paise   BIGINT NOT NULL CHECK (initial_cash_paise >= 0),
    cash_paise           BIGINT NOT NULL CHECK (cash_paise >= 0),
    reserved_cash_paise  BIGINT NOT NULL CHECK (reserved_cash_paise >= 0),
    realized_pnl_paise   BIGINT NOT NULL DEFAULT 0,
    total_charges_paise  BIGINT NOT NULL DEFAULT 0,
    ledger_hash          TEXT NOT NULL,
    created_at_utc       TIMESTAMPTZ NOT NULL,
    updated_at_utc       TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS sim_orders (
    order_id             TEXT PRIMARY KEY,
    schema_version       TEXT NOT NULL,
    client_order_id      TEXT NOT NULL,
    account_id           TEXT NOT NULL REFERENCES paper_accounts(account_id),
    mode                 TEXT NOT NULL CHECK (mode IN ('fixture', 'paper', 'live_read_only')),
    instrument_id        TEXT NOT NULL,
    exchange             TEXT NOT NULL,
    segment              TEXT NOT NULL,
    side                 TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    order_type           TEXT NOT NULL CHECK (order_type IN ('MARKET', 'LIMIT')),
    product              TEXT NOT NULL CHECK (product IN ('CNC', 'MIS')),
    quantity             BIGINT NOT NULL CHECK (quantity > 0),
    filled_qty           BIGINT NOT NULL DEFAULT 0 CHECK (filled_qty >= 0),
    remaining_qty        BIGINT NOT NULL CHECK (remaining_qty >= 0),
    limit_price_paise    BIGINT NULL,
    reserved_cash_paise  BIGINT NOT NULL DEFAULT 0,
    status               TEXT NOT NULL,
    reject_code          TEXT NULL,
    reject_reason        TEXT NULL,
    fill_model_version   TEXT NOT NULL,
    correlation_id       TEXT NOT NULL,
    created_at_utc       TIMESTAMPTZ NOT NULL,
    effective_at_utc     TIMESTAMPTZ NOT NULL,
    updated_at_utc       TIMESTAMPTZ NOT NULL,
    cancelled_at_utc     TIMESTAMPTZ NULL,
    UNIQUE (account_id, client_order_id)
);

CREATE TABLE IF NOT EXISTS sim_fills (
    fill_id               TEXT PRIMARY KEY,
    schema_version        TEXT NOT NULL,
    sequence              BIGINT NOT NULL,
    order_id              TEXT NOT NULL REFERENCES sim_orders(order_id),
    account_id            TEXT NOT NULL REFERENCES paper_accounts(account_id),
    instrument_id         TEXT NOT NULL,
    side                  TEXT NOT NULL CHECK (side IN ('BUY', 'SELL')),
    quantity              BIGINT NOT NULL CHECK (quantity > 0),
    price_paise           BIGINT NOT NULL CHECK (price_paise > 0),
    gross_value_paise     BIGINT NOT NULL CHECK (gross_value_paise > 0),
    brokerage_paise       BIGINT NOT NULL,
    stt_paise             BIGINT NOT NULL,
    exchange_txn_paise    BIGINT NOT NULL,
    sebi_fee_paise        BIGINT NOT NULL,
    stamp_duty_paise      BIGINT NOT NULL,
    gst_paise             BIGINT NOT NULL,
    total_charges_paise   BIGINT NOT NULL,
    net_cash_delta_paise  BIGINT NOT NULL,
    fill_model_version    TEXT NOT NULL,
    quote_id              TEXT NOT NULL,
    quote_source          TEXT NOT NULL,
    quote_observed_at_utc TIMESTAMPTZ NOT NULL,
    quote_ingested_at_utc TIMESTAMPTZ NOT NULL,
    executed_at_utc       TIMESTAMPTZ NOT NULL,
    is_partial            BOOLEAN NOT NULL
);

CREATE TABLE IF NOT EXISTS ledger_entries (
    sequence            BIGINT NOT NULL,
    entry_id            TEXT PRIMARY KEY,
    schema_version      TEXT NOT NULL,
    account_id          TEXT NOT NULL REFERENCES paper_accounts(account_id),
    timestamp_utc       TIMESTAMPTZ NOT NULL,
    entry_type          TEXT NOT NULL,
    ref_id              TEXT NOT NULL,
    instrument_id       TEXT NULL,
    cash_delta_paise    BIGINT NOT NULL,
    position_qty_delta  BIGINT NOT NULL,
    avg_price_paise     BIGINT NULL,
    postings_json       JSONB NOT NULL,
    prev_hash           TEXT NOT NULL,
    entry_hash          TEXT NOT NULL,
    UNIQUE (account_id, sequence)
);

CREATE INDEX IF NOT EXISTS idx_sim_orders_account_status ON sim_orders(account_id, status);
CREATE INDEX IF NOT EXISTS idx_sim_fills_order ON sim_fills(order_id);
CREATE INDEX IF NOT EXISTS idx_ledger_entries_account_seq ON ledger_entries(account_id, sequence);
