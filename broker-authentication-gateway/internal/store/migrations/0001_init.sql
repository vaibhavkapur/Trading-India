-- Broker authentication gateway metadata, version 1.
-- {s} is replaced with the mode's schema name (authgw_<mode>).
-- No credential is ever stored here: tokens live in the encrypted vault.

CREATE TABLE {s}.meta (
    key   text PRIMARY KEY,
    value text NOT NULL
);

CREATE TABLE {s}.accounts (
    id  text PRIMARY KEY,
    doc jsonb NOT NULL
);

-- Login sessions hold only SHA-256 digests of the state and nonce.
CREATE TABLE {s}.sessions (
    id           text PRIMARY KEY,
    state_sha256 text NOT NULL UNIQUE,
    nonce_sha256 text NOT NULL UNIQUE,
    status       text NOT NULL,
    expires_at   timestamptz NOT NULL,
    doc          jsonb NOT NULL
);
CREATE INDEX sessions_expires_at ON {s}.sessions (expires_at);

CREATE TABLE {s}.tokens (
    id             text PRIMARY KEY,
    account_ref_id text NOT NULL,
    generation     integer NOT NULL,
    status         text NOT NULL,
    doc            jsonb NOT NULL,
    UNIQUE (account_ref_id, generation)
);

CREATE TABLE {s}.handles (
    id             text PRIMARY KEY,
    account_ref_id text NOT NULL,
    status         text NOT NULL,
    created_at     timestamptz NOT NULL,
    doc            jsonb NOT NULL
);
CREATE INDEX handles_account ON {s}.handles (account_ref_id);

-- seq is the order of storage. It decides which of two snapshots observed at
-- the same instant is the latest.
CREATE TABLE {s}.capability_snapshots (
    id             text PRIMARY KEY,
    seq            bigint GENERATED ALWAYS AS IDENTITY,
    account_ref_id text NOT NULL,
    observed_at    timestamptz NOT NULL,
    doc            jsonb NOT NULL
);
CREATE INDEX capability_snapshots_account ON {s}.capability_snapshots (account_ref_id, observed_at DESC, seq DESC);

CREATE TABLE {s}.static_ip_attestations (
    account_ref_id text PRIMARY KEY,
    doc            jsonb NOT NULL
);

-- Append-only, redacted audit trail.
CREATE TABLE {s}.audit (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    doc jsonb NOT NULL
);
