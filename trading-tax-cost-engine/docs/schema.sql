-- PostgreSQL 16+ exact fixed-point schema for Indian Trading Tax & Cost Engine.
-- Monetary values use NUMERIC(20, 6); all timestamps are persisted in UTC (TIMESTAMPTZ).
-- Indian market dates (trade_date_ist, effective_date) are stored as DATE in Asia/Kolkata calendar.

CREATE TABLE IF NOT EXISTS source_register_entries (
    source_id           TEXT PRIMARY KEY,
    category            TEXT NOT NULL,
    provider            TEXT NOT NULL,
    title               TEXT NOT NULL,
    url                 TEXT NOT NULL,
    effective_from      DATE NOT NULL,
    effective_to        DATE,
    verified_on         DATE NOT NULL,
    verification_status TEXT NOT NULL,
    notes               TEXT NOT NULL DEFAULT '',
    ingested_at_utc     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS fee_schedules (
    schedule_id         TEXT PRIMARY KEY,
    schema_version      TEXT NOT NULL,
    broker              TEXT NOT NULL,
    exchange            TEXT NOT NULL,
    segment             TEXT NOT NULL,
    product             TEXT NOT NULL,
    side                TEXT NOT NULL,
    effective_date      DATE NOT NULL,
    effective_to        DATE,
    source_id           TEXT NOT NULL REFERENCES source_register_entries(source_id),
    stt_rate            NUMERIC(12, 8),
    exchange_txn_rate   NUMERIC(12, 8),
    ipft_rate           NUMERIC(12, 8),
    sebi_fee_rate       NUMERIC(12, 8),
    stamp_duty_rate     NUMERIC(12, 8),
    dp_charge_flat      NUMERIC(20, 6),
    gst_rate            NUMERIC(12, 8),
    schedule_json       JSONB NOT NULL,
    ingested_at_utc     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_fee_schedules_lookup
    ON fee_schedules (broker, exchange, segment, product, side, effective_date);

CREATE TABLE IF NOT EXISTS charge_breakdowns (
    breakdown_id        TEXT PRIMARY KEY,
    trade_id            TEXT NOT NULL,
    order_id            TEXT NOT NULL,
    schedule_id         TEXT NOT NULL,
    trade_date_ist      DATE NOT NULL,
    observed_at_utc     TIMESTAMPTZ NOT NULL,
    ingested_at_utc     TIMESTAMPTZ NOT NULL,
    execution_mode      TEXT NOT NULL,
    currency            TEXT NOT NULL DEFAULT 'INR',
    turnover            NUMERIC(20, 6) NOT NULL,
    brokerage           NUMERIC(20, 6),
    stt                 NUMERIC(20, 6),
    exchange_txn        NUMERIC(20, 6),
    ipft                NUMERIC(20, 6),
    sebi_fee            NUMERIC(20, 6),
    stamp_duty          NUMERIC(20, 6),
    dp_charges          NUMERIC(20, 6),
    gst                 NUMERIC(20, 6),
    total_charges       NUMERIC(20, 6),
    authoritative       BOOLEAN NOT NULL,
    payload_json        JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS realized_pnl_events (
    realized_id                         TEXT PRIMARY KEY,
    close_trade_id                      TEXT NOT NULL,
    close_date_ist                      DATE NOT NULL,
    lot_method                          TEXT NOT NULL,
    tax_bucket                          TEXT NOT NULL,
    gross_pnl                           NUMERIC(20, 6) NOT NULL,
    total_charges                       NUMERIC(20, 6) NOT NULL,
    stt_paid                            NUMERIC(20, 6) NOT NULL,
    net_pnl_after_all_charges           NUMERIC(20, 6) NOT NULL,
    tax_input_net_gain_excluding_stt    NUMERIC(20, 6) NOT NULL,
    requires_professional_review        BOOLEAN NOT NULL,
    payload_json                        JSONB NOT NULL,
    created_at_utc                      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS reconciliation_reports (
    reconciliation_id   TEXT PRIMARY KEY,
    discrepancy_count   INTEGER NOT NULL,
    payload_json        JSONB NOT NULL,
    generated_at_utc    TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS fy_summary_reports (
    report_id           TEXT PRIMARY KEY,
    financial_year      TEXT NOT NULL,
    lot_method          TEXT NOT NULL,
    payload_json        JSONB NOT NULL,
    generated_at_utc    TIMESTAMPTZ NOT NULL
);
