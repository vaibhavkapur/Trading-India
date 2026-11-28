package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"

	"trading-india/trading-terminal/internal/domain"
)

// PostgresStore implements TerminalStore against PostgreSQL via database/sql.
// Callers supply an opened *sql.DB (with any registered postgres driver such as lib/pq or pgx/stdlib).
type PostgresStore struct {
	db *sql.DB
}

func NewPostgresStore(db *sql.DB) (*PostgresStore, error) {
	if db == nil {
		return nil, fmt.Errorf("postgres db handle is nil")
	}
	return &PostgresStore{db: db}, nil
}

// InitSchema applies the idempotent PostgreSQL DDL for terminal previews, receipts, blotter, and audit logs.
func (p *PostgresStore) InitSchema(ctx context.Context) error {
	const ddl = `
CREATE TABLE IF NOT EXISTS terminal_risk_previews (
	preview_id TEXT PRIMARY KEY,
	account_id TEXT NOT NULL,
	ticket_hash TEXT NOT NULL,
	payload JSONB NOT NULL,
	created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE TABLE IF NOT EXISTS terminal_approval_receipts (
	receipt_id TEXT PRIMARY KEY,
	preview_id TEXT NOT NULL,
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
	receipt_id TEXT NOT NULL,
	status TEXT NOT NULL,
	execution_mode TEXT NOT NULL,
	payload JSONB NOT NULL,
	created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
	updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_terminal_orders_account ON terminal_blotter_orders (account_id, created_at DESC);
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
CREATE INDEX IF NOT EXISTS idx_terminal_audit_account ON terminal_audit_events (account_id, sequence DESC);
`
	_, err := p.db.ExecContext(ctx, ddl)
	return err
}

func (p *PostgresStore) SavePreview(ctx context.Context, prev domain.RiskPreview) error {
	raw, err := json.Marshal(prev)
	if err != nil {
		return err
	}
	_, err = p.db.ExecContext(ctx,
		`INSERT INTO terminal_risk_previews (preview_id, account_id, ticket_hash, payload)
		 VALUES ($1, $2, $3, $4)
		 ON CONFLICT (preview_id) DO UPDATE SET payload = EXCLUDED.payload`,
		prev.PreviewID, prev.AccountID, prev.TicketHash, string(raw),
	)
	return err
}

func (p *PostgresStore) GetPreview(ctx context.Context, previewID string) (domain.RiskPreview, error) {
	var raw string
	err := p.db.QueryRowContext(ctx,
		`SELECT payload FROM terminal_risk_previews WHERE preview_id = $1`, previewID,
	).Scan(&raw)
	if errors.Is(err, sql.ErrNoRows) {
		return domain.RiskPreview{}, domain.NewFieldError(domain.ErrNotFound, "preview_id", "risk preview not found")
	}
	if err != nil {
		return domain.RiskPreview{}, err
	}
	var out domain.RiskPreview
	if err := json.Unmarshal([]byte(raw), &out); err != nil {
		return domain.RiskPreview{}, err
	}
	return out, nil
}

func (p *PostgresStore) SaveReceipt(ctx context.Context, r domain.ApprovalReceipt) error {
	raw, err := json.Marshal(r)
	if err != nil {
		return err
	}
	_, err = p.db.ExecContext(ctx,
		`INSERT INTO terminal_approval_receipts (receipt_id, preview_id, account_id, ticket_hash, preview_digest, used, payload)
		 VALUES ($1, $2, $3, $4, $5, $6, $7)
		 ON CONFLICT (receipt_id) DO UPDATE SET used = EXCLUDED.used, payload = EXCLUDED.payload`,
		r.ReceiptID, r.PreviewID, r.AccountID, r.TicketHash, r.PreviewDigest, r.Used, string(raw),
	)
	return err
}

func (p *PostgresStore) GetReceipt(ctx context.Context, receiptID string) (domain.ApprovalReceipt, error) {
	var raw string
	var used bool
	err := p.db.QueryRowContext(ctx,
		`SELECT payload, used FROM terminal_approval_receipts WHERE receipt_id = $1`, receiptID,
	).Scan(&raw, &used)
	if errors.Is(err, sql.ErrNoRows) {
		return domain.ApprovalReceipt{}, domain.NewFieldError(domain.ErrNotFound, "receipt_id", "approval receipt not found")
	}
	if err != nil {
		return domain.ApprovalReceipt{}, err
	}
	var out domain.ApprovalReceipt
	if err := json.Unmarshal([]byte(raw), &out); err != nil {
		return domain.ApprovalReceipt{}, err
	}
	out.Used = used
	return out, nil
}

func (p *PostgresStore) MarkReceiptUsed(ctx context.Context, receiptID string) error {
	res, err := p.db.ExecContext(ctx,
		`UPDATE terminal_approval_receipts SET used = TRUE WHERE receipt_id = $1 AND used = FALSE`, receiptID,
	)
	if err != nil {
		return err
	}
	n, err := res.RowsAffected()
	if err != nil {
		return err
	}
	if n == 0 {
		return domain.NewError(domain.ErrApprovalAlreadyUsed, "approval receipt already consumed or missing")
	}
	return nil
}

func (p *PostgresStore) SaveOrder(ctx context.Context, o domain.OrderBlotterEntry) error {
	raw, err := json.Marshal(o)
	if err != nil {
		return err
	}
	_, err = p.db.ExecContext(ctx,
		`INSERT INTO terminal_blotter_orders (order_id, account_id, receipt_id, status, execution_mode, payload)
		 VALUES ($1, $2, $3, $4, $5, $6)
		 ON CONFLICT (order_id) DO UPDATE SET status = EXCLUDED.status, payload = EXCLUDED.payload, updated_at = NOW()`,
		o.OrderID, o.AccountID, o.ReceiptID, string(o.Status), string(o.ExecutionMode), string(raw),
	)
	return err
}

func (p *PostgresStore) GetOrder(ctx context.Context, orderID string) (domain.OrderBlotterEntry, error) {
	var raw string
	err := p.db.QueryRowContext(ctx,
		`SELECT payload FROM terminal_blotter_orders WHERE order_id = $1`, orderID,
	).Scan(&raw)
	if errors.Is(err, sql.ErrNoRows) {
		return domain.OrderBlotterEntry{}, domain.NewFieldError(domain.ErrNotFound, "order_id", "order not found")
	}
	if err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	var out domain.OrderBlotterEntry
	if err := json.Unmarshal([]byte(raw), &out); err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	return out, nil
}

func (p *PostgresStore) ListOrdersByAccount(ctx context.Context, accountID string) ([]domain.OrderBlotterEntry, error) {
	rows, err := p.db.QueryContext(ctx,
		`SELECT payload FROM terminal_blotter_orders WHERE account_id = $1 ORDER BY created_at DESC, order_id DESC`, accountID,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]domain.OrderBlotterEntry, 0)
	for rows.Next() {
		var raw string
		if err := rows.Scan(&raw); err != nil {
			return nil, err
		}
		var entry domain.OrderBlotterEntry
		if err := json.Unmarshal([]byte(raw), &entry); err != nil {
			return nil, err
		}
		out = append(out, entry)
	}
	return out, rows.Err()
}

func (p *PostgresStore) AppendAudit(ctx context.Context, ev domain.AuditEvent) (domain.AuditEvent, error) {
	ev.SchemaVersion = domain.SchemaVersionV1
	raw, err := json.Marshal(ev)
	if err != nil {
		return domain.AuditEvent{}, err
	}
	var seq int64
	err = p.db.QueryRowContext(ctx,
		`INSERT INTO terminal_audit_events (event_id, account_id, account_ref, correlation_id, action, outcome, error_code, payload)
		 VALUES ($1, $2, $3, $4, $5, $6, $7, $8) RETURNING sequence`,
		ev.EventID, ev.AccountID, ev.AccountRef, ev.CorrelationID, ev.Action, ev.Outcome, string(ev.ErrorCode), string(raw),
	).Scan(&seq)
	if err != nil {
		return domain.AuditEvent{}, err
	}
	ev.Sequence = seq
	return ev, nil
}

func (p *PostgresStore) ListAuditByAccount(ctx context.Context, accountID string) ([]domain.AuditEvent, error) {
	rows, err := p.db.QueryContext(ctx,
		`SELECT sequence, payload FROM terminal_audit_events WHERE account_id = $1 ORDER BY sequence DESC`, accountID,
	)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := make([]domain.AuditEvent, 0)
	for rows.Next() {
		var seq int64
		var raw string
		if err := rows.Scan(&seq, &raw); err != nil {
			return nil, err
		}
		var ev domain.AuditEvent
		if err := json.Unmarshal([]byte(raw), &ev); err != nil {
			return nil, err
		}
		ev.Sequence = seq
		out = append(out, ev)
	}
	return out, rows.Err()
}

func (p *PostgresStore) Reset(ctx context.Context) error {
	_, err := p.db.ExecContext(ctx,
		`TRUNCATE TABLE terminal_audit_events, terminal_blotter_orders, terminal_approval_receipts, terminal_risk_previews RESTART IDENTITY`,
	)
	return err
}

func (p *PostgresStore) Close() error {
	return p.db.Close()
}
