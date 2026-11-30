-- Flagship-owned transactional state. One database per mode (iatp_fixture, iatp_paper).
-- Every row that can leave this database carries the mode tag; cross-mode rows are rejected by CHECK.
-- Sibling components keep their own native stores; where a sibling owns the truth (paper ledger,
-- OMS journal, gateway receipts) this schema holds references and projections only.

CREATE SCHEMA identity;
CREATE SCHEMA reference;
CREATE SCHEMA workflow;
CREATE SCHEMA ledger;
CREATE SCHEMA analytics;
CREATE SCHEMA operations;

CREATE TABLE operations.platform (
    singleton        boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    mode             text NOT NULL CHECK (mode IN ('fixture', 'paper')),
    scenario_id      text NOT NULL,
    scenario_hash    text NOT NULL,
    virtual_now      timestamptz NOT NULL,
    market_cursor    bigint NOT NULL DEFAULT 0,          -- cursor into the market-data-aggregator stream
    kill_switch      boolean NOT NULL DEFAULT false,
    kill_reason      text,
    kill_actor       text,
    kill_changed_at  timestamptz,
    policy_revision  text NOT NULL,
    fee_revision     text NOT NULL
);

-- ---------------------------------------------------------------- identity
CREATE TABLE identity.workspaces (
    workspace_id text PRIMARY KEY,
    name         text NOT NULL
);

CREATE TABLE identity.users (
    user_id      text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES identity.workspaces,
    display_name text NOT NULL,
    roles        text[] NOT NULL
);

CREATE TABLE identity.accounts (
    account_ref     text PRIMARY KEY,
    workspace_id    text NOT NULL REFERENCES identity.workspaces,
    broker          text NOT NULL CHECK (broker IN ('zerodha', 'groww', 'upstox', 'dhan')),
    alias           text NOT NULL,
    mode            text NOT NULL,
    paper_execution boolean NOT NULL
);

CREATE TABLE identity.grants (
    grant_id      text PRIMARY KEY,
    grant_version integer NOT NULL CHECK (grant_version >= 1),
    workspace_id  text NOT NULL REFERENCES identity.workspaces,
    owner_id      text NOT NULL REFERENCES identity.users,
    account_ref   text NOT NULL REFERENCES identity.accounts,
    mode          text NOT NULL,
    capabilities  text[] NOT NULL,
    issued_at     timestamptz NOT NULL,
    expires_at    timestamptz NOT NULL,
    revoked_at    timestamptz,
    revoke_reason text
);
CREATE INDEX grants_account ON identity.grants (account_ref);

CREATE TABLE identity.sessions (
    session_hash text PRIMARY KEY,            -- sha256 of the opaque cookie value; the value is never stored
    user_id      text NOT NULL REFERENCES identity.users,
    csrf_hash    text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now(),
    expires_at   timestamptz NOT NULL
);

-- ---------------------------------------------------------------- reference
CREATE TABLE reference.instrument_snapshots (
    listing_id  text NOT NULL,
    as_of       date NOT NULL,
    doc         jsonb NOT NULL,               -- InstrumentRef/v1 as returned by instrument-master-service
    evidence    jsonb NOT NULL,
    PRIMARY KEY (listing_id, as_of)
);

CREATE TABLE reference.quotes (
    listing_id   text NOT NULL,
    broker       text NOT NULL,
    bid_paise    bigint,
    ask_paise    bigint,
    bid_qty      bigint,
    ask_qty      bigint,
    last_paise   bigint,
    source_time  timestamptz,
    received_at  timestamptz NOT NULL,
    event_id     text NOT NULL,
    gap          boolean NOT NULL DEFAULT false,   -- source currently disconnected
    PRIMARY KEY (listing_id, broker),
    CHECK (bid_paise IS NULL OR bid_paise > 0),
    CHECK (ask_paise IS NULL OR ask_paise > 0)
);

CREATE TABLE reference.market_events_seen (
    event_id text PRIMARY KEY                  -- duplicate deliveries are applied once
);

-- ---------------------------------------------------------------- workflow
CREATE TABLE workflow.agent_sessions (
    session_id   text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES identity.workspaces,
    user_id      text NOT NULL REFERENCES identity.users,
    created_at   timestamptz NOT NULL,
    transcript   jsonb NOT NULL DEFAULT '[]'
);

CREATE TABLE workflow.proposals (
    proposal_id    text PRIMARY KEY,
    workspace_id   text NOT NULL REFERENCES identity.workspaces,
    owner_id       text NOT NULL REFERENCES identity.users,
    account_ref    text NOT NULL REFERENCES identity.accounts,
    mode           text NOT NULL,
    status         text NOT NULL CHECK (status IN ('AWAITING_APPROVAL', 'REJECTED', 'EXPIRED', 'APPROVED', 'CONSUMED')),
    terms_hash     text,                        -- null when rejected before terms existed
    doc            jsonb NOT NULL,              -- OrderProposal/v1 (or the rejected preview)
    native_gate    jsonb,                       -- gate proposal id + native terms hash (approval authority evidence)
    correlation_id text NOT NULL,
    created_at     timestamptz NOT NULL,
    expires_at     timestamptz
);
CREATE INDEX proposals_ws ON workflow.proposals (workspace_id, created_at);

CREATE TABLE workflow.approvals (
    approval_id  text PRIMARY KEY,
    proposal_id  text NOT NULL UNIQUE REFERENCES workflow.proposals,   -- one approval per proposal
    terms_hash   text NOT NULL,
    approver_id  text NOT NULL REFERENCES identity.users,
    workspace_id text NOT NULL REFERENCES identity.workspaces,
    nonce        text NOT NULL UNIQUE,                                 -- single use
    doc          jsonb NOT NULL,                                       -- ApprovalReceipt/v1
    native_gate  jsonb,
    approved_at  timestamptz NOT NULL,
    expires_at   timestamptz NOT NULL,
    consumed_at  timestamptz,
    consumed_by  text                                                  -- command_id
);

CREATE TABLE workflow.idempotency (
    workspace_id    text NOT NULL,
    scope           text NOT NULL,              -- 'approve' | 'order' | 'cancel' | 'kill-switch' | 'research'
    idempotency_key text NOT NULL,
    payload_hash    text NOT NULL,
    response        jsonb NOT NULL,
    status_code     integer NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (workspace_id, scope, idempotency_key)
);

CREATE TABLE workflow.orders (
    order_id            text PRIMARY KEY,
    workspace_id        text NOT NULL REFERENCES identity.workspaces,
    account_ref         text NOT NULL REFERENCES identity.accounts,
    mode                text NOT NULL,
    proposal_id         text NOT NULL UNIQUE REFERENCES workflow.proposals,   -- one order per proposal
    approval_id         text NOT NULL UNIQUE REFERENCES workflow.approvals,   -- one order per approval
    command_id          text NOT NULL UNIQUE,
    command             jsonb NOT NULL,          -- AuthorizedCommand/v1
    listing_id          text NOT NULL,
    broker              text NOT NULL,
    side                text NOT NULL CHECK (side IN ('BUY', 'SELL')),
    quantity            bigint NOT NULL CHECK (quantity > 0),
    limit_paise         bigint NOT NULL CHECK (limit_paise > 0),
    state               text NOT NULL,
    version             integer NOT NULL DEFAULT 1,
    cumulative_quantity bigint NOT NULL DEFAULT 0,
    native              jsonb NOT NULL DEFAULT '{}',   -- oms / gateway / paper identifiers
    reason              text,
    correlation_id      text NOT NULL,
    created_at          timestamptz NOT NULL,
    updated_at          timestamptz NOT NULL,
    CHECK (cumulative_quantity >= 0 AND cumulative_quantity <= quantity)
);
CREATE INDEX orders_ws ON workflow.orders (workspace_id, created_at);
CREATE INDEX orders_open ON workflow.orders (state) WHERE state IN ('QUEUED', 'SUBMITTED', 'PARTIALLY_FILLED', 'CANCEL_PENDING', 'UNKNOWN');

CREATE TABLE workflow.reservations (
    reservation_id  text PRIMARY KEY,
    order_id        text NOT NULL UNIQUE REFERENCES workflow.orders DEFERRABLE INITIALLY DEFERRED,
    account_ref     text NOT NULL REFERENCES identity.accounts,
    kind            text NOT NULL CHECK (kind IN ('cash', 'shares')),
    listing_id      text,
    reserved_paise  bigint NOT NULL DEFAULT 0 CHECK (reserved_paise >= 0),
    reserved_units  bigint NOT NULL DEFAULT 0 CHECK (reserved_units >= 0),
    exposure_paise  bigint NOT NULL DEFAULT 0 CHECK (exposure_paise >= 0),   -- open notional counted toward exposure limits
    status          text NOT NULL CHECK (status IN ('open', 'released')),
    created_at      timestamptz NOT NULL,
    released_at     timestamptz,
    release_reason  text
);
CREATE INDEX reservations_open ON workflow.reservations (account_ref) WHERE status = 'open';

CREATE TABLE workflow.outbox (
    job_id       bigserial PRIMARY KEY,
    order_id     text NOT NULL REFERENCES workflow.orders DEFERRABLE INITIALLY DEFERRED,
    kind         text NOT NULL CHECK (kind IN ('dispatch', 'cancel', 'evidence')),
    payload      jsonb NOT NULL,
    state        text NOT NULL CHECK (state IN ('pending', 'dispatching', 'done', 'uncertain', 'blocked', 'failed')),
    lease_owner  text,
    lease_epoch  bigint NOT NULL DEFAULT 0,      -- fencing token: a worker may only complete the epoch it claimed
    lease_until  timestamptz,
    attempts     integer NOT NULL DEFAULT 0,
    last_error   text,
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX outbox_ready ON workflow.outbox (job_id) WHERE state IN ('pending', 'dispatching', 'uncertain');
CREATE UNIQUE INDEX outbox_one_dispatch ON workflow.outbox (order_id) WHERE kind = 'dispatch';

CREATE TABLE workflow.order_events (
    event_seq   bigserial PRIMARY KEY,
    order_id    text NOT NULL REFERENCES workflow.orders DEFERRABLE INITIALLY DEFERRED,
    version     integer NOT NULL,
    doc         jsonb NOT NULL,                  -- OrderEvent/v1
    occurred_at timestamptz NOT NULL,
    UNIQUE (order_id, version)
);

CREATE TABLE workflow.fill_refs (
    execution_id text PRIMARY KEY,               -- applied exactly once
    order_id     text NOT NULL REFERENCES workflow.orders,
    doc          jsonb NOT NULL,                 -- Fill/v1
    quantity     bigint NOT NULL CHECK (quantity > 0),
    price_paise  bigint NOT NULL CHECK (price_paise > 0),
    executed_at  timestamptz NOT NULL,
    applied_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX fill_refs_order ON workflow.fill_refs (order_id);

-- ---------------------------------------------------------------- ledger (projection of the paper platform's ledger)
CREATE TABLE ledger.paper_accounts (
    account_ref     text PRIMARY KEY REFERENCES identity.accounts,
    mode            text NOT NULL,
    cash_paise      bigint NOT NULL,              -- settled virtual cash as last read from the paper ledger
    native_reserved bigint NOT NULL DEFAULT 0,    -- the paper platform's own open reservations
    as_of           timestamptz NOT NULL
);

CREATE TABLE ledger.paper_positions (
    account_ref text NOT NULL REFERENCES identity.accounts,
    listing_id  text NOT NULL,
    quantity    bigint NOT NULL,
    reserved    bigint NOT NULL DEFAULT 0,
    as_of       timestamptz NOT NULL,
    PRIMARY KEY (account_ref, listing_id)
);

CREATE TABLE ledger.ledger_transactions (
    transaction_id text PRIMARY KEY,
    mode           text NOT NULL,
    debit_paise    bigint NOT NULL,
    credit_paise   bigint NOT NULL,
    posted_at      timestamptz NOT NULL,
    CHECK (debit_paise = credit_paise)            -- a transaction that does not balance cannot be stored
);

CREATE TABLE ledger.ledger_entries (
    entry_id       text PRIMARY KEY,
    transaction_id text NOT NULL REFERENCES ledger.ledger_transactions DEFERRABLE INITIALLY DEFERRED,
    doc            jsonb NOT NULL,                -- LedgerEntry/v1
    ledger_account text NOT NULL,
    debit_paise    bigint NOT NULL CHECK (debit_paise >= 0),
    credit_paise   bigint NOT NULL CHECK (credit_paise >= 0),
    posted_at      timestamptz NOT NULL
);

-- ---------------------------------------------------------------- analytics
CREATE TABLE analytics.research_jobs (
    run_id        text PRIMARY KEY,
    workspace_id  text NOT NULL REFERENCES identity.workspaces,
    user_id       text NOT NULL REFERENCES identity.users,
    template_id   text NOT NULL,
    parameters    jsonb NOT NULL,
    status        text NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    cancel_requested boolean NOT NULL DEFAULT false,
    lease_owner   text,
    lease_until   timestamptz,
    submitted_at  timestamptz NOT NULL DEFAULT now(),
    started_at    timestamptz,
    finished_at   timestamptz,
    runtime_ms    bigint,
    error         text,
    doc           jsonb                           -- StrategyRun/v1 once finished
);
CREATE INDEX research_ready ON analytics.research_jobs (submitted_at) WHERE status = 'queued';

CREATE TABLE analytics.artifact_manifests (
    artifact_id  text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES identity.workspaces,
    kind         text NOT NULL,
    subject      text NOT NULL,
    doc          jsonb NOT NULL,                  -- ResearchArtifact/v1
    output_hash  text NOT NULL,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE analytics.portfolio_snapshots (
    snapshot_id  text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES identity.workspaces,
    account_ref  text NOT NULL REFERENCES identity.accounts,
    doc          jsonb NOT NULL,                  -- PortfolioSnapshot/v1 (broker read namespace; never feeds the paper ledger)
    as_of        timestamptz NOT NULL
);
CREATE INDEX portfolio_latest ON analytics.portfolio_snapshots (account_ref, as_of DESC);

-- ---------------------------------------------------------------- operations
CREATE TABLE operations.reconciliation_cases (
    case_id      text PRIMARY KEY,
    workspace_id text NOT NULL REFERENCES identity.workspaces,
    doc          jsonb NOT NULL,                  -- ReconciliationCase/v1; review_history is append-only
    status       text NOT NULL,
    opened_at    timestamptz NOT NULL
);

CREATE TABLE operations.audit_events (
    seq            bigserial PRIMARY KEY,
    workspace_id   text NOT NULL,
    correlation_id text NOT NULL,
    actor          text NOT NULL,
    action         text NOT NULL,
    outcome        text NOT NULL,
    detail         jsonb NOT NULL,                -- redacted: aliases and ids only, never tokens
    occurred_at    timestamptz NOT NULL,
    prev_hash      text NOT NULL,
    hash           text NOT NULL                  -- sha256 over (prev_hash, canonical event): tamper-evident, not tamper-proof
);
CREATE INDEX audit_corr ON operations.audit_events (workspace_id, correlation_id, seq);

CREATE TABLE operations.events (
    cursor       bigserial PRIMARY KEY,           -- monotone SSE cursor
    workspace_id text NOT NULL,
    doc          jsonb NOT NULL,                  -- platform.event/v1
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX events_ws ON operations.events (workspace_id, cursor);

CREATE TABLE operations.component_health (
    component  text PRIMARY KEY,
    status     text NOT NULL,
    detail     jsonb NOT NULL,
    checked_at timestamptz NOT NULL
);

-- Append-only guards: lifecycle evidence, fills, ledger and audit are never edited or deleted.
CREATE FUNCTION operations.reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '% on %.% is not allowed: this table is append-only', TG_OP, TG_TABLE_SCHEMA, TG_TABLE_NAME;
END $$;

CREATE TRIGGER order_events_append_only BEFORE UPDATE OR DELETE ON workflow.order_events
    FOR EACH ROW EXECUTE FUNCTION operations.reject_mutation();
CREATE TRIGGER fill_refs_append_only BEFORE UPDATE OR DELETE ON workflow.fill_refs
    FOR EACH ROW EXECUTE FUNCTION operations.reject_mutation();
CREATE TRIGGER ledger_entries_append_only BEFORE UPDATE OR DELETE ON ledger.ledger_entries
    FOR EACH ROW EXECUTE FUNCTION operations.reject_mutation();
CREATE TRIGGER ledger_tx_append_only BEFORE UPDATE OR DELETE ON ledger.ledger_transactions
    FOR EACH ROW EXECUTE FUNCTION operations.reject_mutation();
CREATE TRIGGER audit_append_only BEFORE UPDATE OR DELETE ON operations.audit_events
    FOR EACH ROW EXECUTE FUNCTION operations.reject_mutation();
