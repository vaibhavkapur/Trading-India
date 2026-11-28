-- SEBI Retail Algo Compliance Engine — PostgreSQL Reference Schema (001_init.sql)
-- Used when deploying with an external PostgreSQL store.
-- Local offline fixture/paper/CI mode uses durable file-backed atomic storage in COMPLIANCE_STATE_DIR.

BEGIN;

CREATE TABLE IF NOT EXISTS source_records (
    id                  TEXT PRIMARY KEY,
    schema_version      TEXT NOT NULL,
    authority           TEXT NOT NULL,
    broker              TEXT,
    title               TEXT NOT NULL,
    url                 TEXT NOT NULL,
    published_date      DATE NOT NULL,
    effective_from_utc  TIMESTAMPTZ NOT NULL,
    effective_until_utc TIMESTAMPTZ,
    last_verified_utc   TIMESTAMPTZ NOT NULL,
    verification_status TEXT NOT NULL,
    summary             TEXT NOT NULL,
    notes               TEXT,
    ingested_at_utc     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS policy_versions (
    id                  TEXT PRIMARY KEY,
    schema_version      TEXT NOT NULL,
    version             TEXT NOT NULL,
    source_url          TEXT NOT NULL,
    effective_from_utc  TIMESTAMPTZ NOT NULL,
    effective_until_utc TIMESTAMPTZ,
    published_at_utc    TIMESTAMPTZ NOT NULL,
    canonical_digest    CHAR(64) NOT NULL,
    reviewer            TEXT,
    approved_at_utc     TIMESTAMPTZ,
    signature_hex       TEXT,
    payload_json        JSONB NOT NULL,
    created_at_utc      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_policy_versions_effective
    ON policy_versions (effective_from_utc, effective_until_utc);

-- Atomic per-account and cross-broker rate window buckets.
-- Increment via INSERT ... ON CONFLICT DO UPDATE ... WHERE used_ops < limit_ops.
CREATE TABLE IF NOT EXISTS rate_window_buckets (
    window_name         TEXT NOT NULL,
    scope_type          TEXT NOT NULL CHECK (scope_type IN ('per_account', 'cross_broker_entity')),
    scope_key_hash      TEXT NOT NULL,
    slot_index          BIGINT NOT NULL,
    used_ops            INTEGER NOT NULL DEFAULT 0 CHECK (used_ops >= 0),
    limit_ops           INTEGER NOT NULL CHECK (limit_ops > 0),
    expires_at_utc      TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (window_name, scope_type, scope_key_hash, slot_index)
);

CREATE INDEX IF NOT EXISTS idx_rate_window_expiry
    ON rate_window_buckets (expires_at_utc);

CREATE TABLE IF NOT EXISTS kill_switch_state (
    singleton_id        SMALLINT PRIMARY KEY DEFAULT 1 CHECK (singleton_id = 1),
    global_active       BOOLEAN NOT NULL DEFAULT FALSE,
    reason              TEXT,
    activated_by        TEXT,
    blocked_brokers     JSONB NOT NULL DEFAULT '[]'::jsonb,
    blocked_accounts    JSONB NOT NULL DEFAULT '[]'::jsonb,
    blocked_algos       JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at_utc      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Immutable append-only hash-chained decision audit log.
CREATE TABLE IF NOT EXISTS audit_records (
    sequence            BIGSERIAL PRIMARY KEY,
    schema_version      TEXT NOT NULL,
    record_id           TEXT NOT NULL UNIQUE,
    timestamp_utc       TIMESTAMPTZ NOT NULL,
    correlation_id      TEXT NOT NULL,
    event_type          TEXT NOT NULL,
    mode                TEXT NOT NULL,
    broker              TEXT,
    action              TEXT,
    account_hash        TEXT,
    entity_hash         TEXT,
    policy_version_id   TEXT,
    policy_digest       CHAR(64),
    verdict             TEXT,
    error_codes         JSONB NOT NULL DEFAULT '[]'::jsonb,
    summary             TEXT NOT NULL,
    prev_hash           CHAR(64) NOT NULL,
    record_hash         CHAR(64) NOT NULL UNIQUE
);

CREATE OR REPLACE FUNCTION prevent_audit_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_records is immutable: % is forbidden', TG_OP;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_records_immutable ON audit_records;
CREATE TRIGGER trg_audit_records_immutable
    BEFORE UPDATE OR DELETE ON audit_records
    FOR EACH ROW EXECUTE FUNCTION prevent_audit_mutation();

COMMIT;
