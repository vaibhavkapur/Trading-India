-- Indian Trade Settlement & Reconciliation Engine
-- Schema Version: v1.0.0
-- Monetary fields use exact NUMERIC(20,4); timestamps persisted in UTC.
-- Append-only immutability is enforced via BEFORE UPDATE OR DELETE triggers.

CREATE TABLE IF NOT EXISTS source_artifacts (
    source_id            TEXT PRIMARY KEY,
    schema_version       TEXT NOT NULL,
    source_type          TEXT NOT NULL,
    broker               TEXT NOT NULL,
    file_name            TEXT NOT NULL,
    content_sha256       TEXT NOT NULL UNIQUE,
    record_count         INTEGER NOT NULL,
    effective_date       DATE NOT NULL,
    observation_time_utc TIMESTAMPTZ NOT NULL,
    first_ingested_utc   TIMESTAMPTZ NOT NULL,
    execution_mode       TEXT NOT NULL,
    payload_json         JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS trade_records (
    trade_id             TEXT PRIMARY KEY,
    schema_version       TEXT NOT NULL,
    broker               TEXT NOT NULL,
    exchange             TEXT NOT NULL,
    segment              TEXT NOT NULL,
    symbol               TEXT NOT NULL,
    isin                 TEXT,
    side                 TEXT NOT NULL,
    quantity             BIGINT NOT NULL CHECK (quantity > 0),
    instrument_unit      TEXT NOT NULL,
    currency             TEXT NOT NULL DEFAULT 'INR',
    price                NUMERIC(20,4) NOT NULL CHECK (price > 0),
    gross_amount         NUMERIC(20,4) NOT NULL,
    total_charges        NUMERIC(20,4),
    trade_date           DATE NOT NULL,
    source_hash          TEXT NOT NULL REFERENCES source_artifacts(content_sha256),
    ingestion_time_utc   TIMESTAMPTZ NOT NULL,
    payload_json         JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS contract_note_lines (
    line_id              TEXT PRIMARY KEY,
    schema_version       TEXT NOT NULL,
    contract_note_no     TEXT NOT NULL,
    line_no              INTEGER NOT NULL CHECK (line_no >= 1),
    broker               TEXT NOT NULL,
    exchange             TEXT NOT NULL,
    segment              TEXT NOT NULL,
    symbol               TEXT NOT NULL,
    isin                 TEXT,
    side                 TEXT NOT NULL,
    quantity             BIGINT NOT NULL CHECK (quantity > 0),
    currency             TEXT NOT NULL DEFAULT 'INR',
    price                NUMERIC(20,4) NOT NULL CHECK (price > 0),
    gross_amount         NUMERIC(20,4) NOT NULL,
    total_charges        NUMERIC(20,4),
    net_amount           NUMERIC(20,4),
    trade_date           DATE NOT NULL,
    settlement_date      DATE,
    source_hash          TEXT NOT NULL REFERENCES source_artifacts(content_sha256),
    ingestion_time_utc   TIMESTAMPTZ NOT NULL,
    payload_json         JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS cash_ledger_entries (
    entry_id             TEXT PRIMARY KEY,
    schema_version       TEXT NOT NULL,
    broker               TEXT NOT NULL,
    posting_date         DATE NOT NULL,
    value_date           DATE NOT NULL,
    category             TEXT NOT NULL,
    currency             TEXT NOT NULL DEFAULT 'INR',
    debit                NUMERIC(20,4),
    credit               NUMERIC(20,4),
    signed_amount        NUMERIC(20,4) NOT NULL,
    running_balance      NUMERIC(20,4),
    reference_id         TEXT,
    source_hash          TEXT NOT NULL REFERENCES source_artifacts(content_sha256),
    ingestion_time_utc   TIMESTAMPTZ NOT NULL,
    payload_json         JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS reconciliation_runs (
    run_id               TEXT PRIMARY KEY,
    schema_version       TEXT NOT NULL,
    correlation_id       TEXT NOT NULL,
    execution_mode       TEXT NOT NULL,
    as_of_date           DATE NOT NULL,
    calendar_version     TEXT NOT NULL,
    total_breaks         INTEGER NOT NULL,
    completed_at_utc     TIMESTAMPTZ NOT NULL,
    payload_json         JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS review_evidence (
    evidence_id          TEXT PRIMARY KEY,
    schema_version       TEXT NOT NULL,
    break_id             TEXT NOT NULL,
    sequence_no          INTEGER NOT NULL,
    reviewer             TEXT NOT NULL,
    action               TEXT NOT NULL,
    note                 TEXT NOT NULL,
    document_hash        TEXT,
    previous_hash        TEXT NOT NULL,
    entry_hash           TEXT NOT NULL UNIQUE,
    recorded_at_utc      TIMESTAMPTZ NOT NULL,
    payload_json         JSONB NOT NULL,
    UNIQUE(break_id, sequence_no)
);

CREATE OR REPLACE FUNCTION reject_historical_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'IMMUTABLE_RECORD: historical ledger and evidence records cannot be updated or deleted'
        USING ERRCODE = 'restrict_violation';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_immutable_sources ON source_artifacts;
CREATE TRIGGER trg_immutable_sources BEFORE UPDATE OR DELETE ON source_artifacts
    FOR EACH ROW EXECUTE FUNCTION reject_historical_mutation();

DROP TRIGGER IF EXISTS trg_immutable_trades ON trade_records;
CREATE TRIGGER trg_immutable_trades BEFORE UPDATE OR DELETE ON trade_records
    FOR EACH ROW EXECUTE FUNCTION reject_historical_mutation();

DROP TRIGGER IF EXISTS trg_immutable_contract_notes ON contract_note_lines;
CREATE TRIGGER trg_immutable_contract_notes BEFORE UPDATE OR DELETE ON contract_note_lines
    FOR EACH ROW EXECUTE FUNCTION reject_historical_mutation();

DROP TRIGGER IF EXISTS trg_immutable_cash_ledger ON cash_ledger_entries;
CREATE TRIGGER trg_immutable_cash_ledger BEFORE UPDATE OR DELETE ON cash_ledger_entries
    FOR EACH ROW EXECUTE FUNCTION reject_historical_mutation();

DROP TRIGGER IF EXISTS trg_immutable_evidence ON review_evidence;
CREATE TRIGGER trg_immutable_evidence BEFORE UPDATE OR DELETE ON review_evidence
    FOR EACH ROW EXECUTE FUNCTION reject_historical_mutation();
