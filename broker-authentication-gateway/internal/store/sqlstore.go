package store

import (
	"context"
	"database/sql"
	_ "embed"
	"encoding/json"
	"errors"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

//go:embed migrations/0001_init.sql
var migration0001 string

// migrations are applied in order, once each, per mode schema.
var migrations = []string{migration0001}

// snapshotsKept is how many capability snapshots are retained per account.
const snapshotsKept = 5

// SQL is a Store on PostgreSQL through database/sql. This package links no
// database driver: the caller opens the *sql.DB, which keeps the core module
// free of third-party dependencies. See the postgres directory.
//
// Each mode gets its own schema (authgw_<mode>), so one database can hold
// several modes without their rows ever sharing a table.
type SQL struct {
	db     *sql.DB
	mode   contract.Mode
	schema string
}

// OpenSQL prepares the mode's schema, applies pending migrations and returns
// the store. It takes ownership of db.
func OpenSQL(ctx context.Context, db *sql.DB, mode contract.Mode) (*SQL, error) {
	if !mode.Valid() {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "store: unknown mode %q", mode)
	}
	// Mode names are a fixed set of lower-case identifiers, so the schema
	// name is safe to place in SQL text.
	s := &SQL{db: db, mode: mode, schema: "authgw_" + string(mode)}
	if err := s.migrate(ctx); err != nil {
		return nil, err
	}
	var got string
	err := db.QueryRowContext(ctx, s.q(`SELECT value FROM {s}.meta WHERE key = 'mode'`)).Scan(&got)
	if err != nil {
		return nil, sqlErr(err, "read schema mode")
	}
	if got != string(mode) {
		return nil, contract.Errorf(contract.CodeModeMismatch, "store: schema %s holds data for mode %q, not %q", s.schema, got, mode)
	}
	return s, nil
}

// q substitutes the schema name into a statement.
func (s *SQL) q(stmt string) string { return strings.ReplaceAll(stmt, "{s}", s.schema) }

func sqlErr(err error, what string) error {
	if err == nil {
		return nil
	}
	if errors.Is(err, sql.ErrNoRows) {
		return ErrNotFound
	}
	var st interface{ SQLState() string }
	if errors.As(err, &st) && st.SQLState() == "23505" {
		return contract.Errorf(contract.CodeConflict, "store: %s: record already exists", what)
	}
	// The driver's message can include statement text; keep only the cause
	// chain, not the wording, in what callers see.
	return contract.Wrap(contract.CodeSourceUnavailable, err, "store: %s failed", what).AsRetryable()
}

func (s *SQL) migrate(ctx context.Context) error {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return sqlErr(err, "begin migration")
	}
	defer func() { _ = tx.Rollback() }()
	// One migrator at a time per schema.
	if _, err := tx.ExecContext(ctx, `SELECT pg_advisory_xact_lock(hashtext($1))`, s.schema); err != nil {
		return sqlErr(err, "lock for migration")
	}
	for _, stmt := range []string{
		`CREATE SCHEMA IF NOT EXISTS {s}`,
		`CREATE TABLE IF NOT EXISTS {s}.schema_migrations (version integer PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())`,
	} {
		if _, err := tx.ExecContext(ctx, s.q(stmt)); err != nil {
			return sqlErr(err, "prepare schema")
		}
	}
	for i, m := range migrations {
		version := i + 1
		var n int
		if err := tx.QueryRowContext(ctx, s.q(`SELECT count(*) FROM {s}.schema_migrations WHERE version = $1`), version).Scan(&n); err != nil {
			return sqlErr(err, "read migrations")
		}
		if n > 0 {
			continue
		}
		for _, stmt := range strings.Split(m, ";\n") {
			if strings.TrimSpace(stripSQLComments(stmt)) == "" {
				continue
			}
			if _, err := tx.ExecContext(ctx, s.q(stmt)); err != nil {
				return sqlErr(err, "apply migration")
			}
		}
		if _, err := tx.ExecContext(ctx, s.q(`INSERT INTO {s}.schema_migrations (version) VALUES ($1)`), version); err != nil {
			return sqlErr(err, "record migration")
		}
		if version == 1 {
			if _, err := tx.ExecContext(ctx, s.q(`INSERT INTO {s}.meta (key, value) VALUES ('mode', $1)`), string(s.mode)); err != nil {
				return sqlErr(err, "record mode")
			}
		}
	}
	return sqlErr(tx.Commit(), "commit migration")
}

func stripSQLComments(stmt string) string {
	var b strings.Builder
	for _, line := range strings.Split(stmt, "\n") {
		if !strings.HasPrefix(strings.TrimSpace(line), "--") {
			b.WriteString(line)
			b.WriteByte('\n')
		}
	}
	return b.String()
}

func (s *SQL) inTx(ctx context.Context, what string, fn func(tx *sql.Tx) error) error {
	tx, err := s.db.BeginTx(ctx, nil)
	if err != nil {
		return sqlErr(err, what)
	}
	defer func() { _ = tx.Rollback() }()
	if err := fn(tx); err != nil {
		return err
	}
	return sqlErr(tx.Commit(), what)
}

func encode(v any) (string, error) {
	raw, err := json.Marshal(v)
	if err != nil {
		return "", contract.Wrap(contract.CodeInternal, err, "store: cannot encode record")
	}
	return string(raw), nil
}

type rowScanner interface{ Scan(dest ...any) error }

func decodeRow[T any](row rowScanner, what string) (T, error) {
	var v T
	var raw []byte
	if err := row.Scan(&raw); err != nil {
		return v, sqlErr(err, what)
	}
	if err := json.Unmarshal(raw, &v); err != nil {
		return v, contract.Wrap(contract.CodeInternal, err, "store: stored %s is corrupt", what)
	}
	return v, nil
}

func decodeRows[T any](rows *sql.Rows, err error, what string) ([]T, error) {
	if err != nil {
		return nil, sqlErr(err, what)
	}
	defer rows.Close()
	out := []T{}
	for rows.Next() {
		v, err := decodeRow[T](rows, what)
		if err != nil {
			return nil, err
		}
		out = append(out, v)
	}
	return out, sqlErr(rows.Err(), what)
}

// Kind implements Store.
func (s *SQL) Kind() string { return "postgres" }

// Ping implements Store.
func (s *SQL) Ping(ctx context.Context) error { return sqlErr(s.db.PingContext(ctx), "ping") }

// Close implements Store.
func (s *SQL) Close() error { return s.db.Close() }

// PutAccount implements Store.
func (s *SQL) PutAccount(ctx context.Context, a contract.BrokerAccountRef) error {
	if err := a.Validate(); err != nil {
		return err
	}
	if err := checkMode(s.mode, "account", a.ID, a.Mode); err != nil {
		return err
	}
	doc, err := encode(a)
	if err != nil {
		return err
	}
	// An account's ID is derived from its content, so an existing row is
	// already the same account; keep it, and with it the original created_at.
	_, err = s.db.ExecContext(ctx, s.q(`INSERT INTO {s}.accounts (id, doc) VALUES ($1, $2::jsonb) ON CONFLICT (id) DO NOTHING`), a.ID, doc)
	return sqlErr(err, "put account")
}

// GetAccount implements Store.
func (s *SQL) GetAccount(ctx context.Context, id string) (contract.BrokerAccountRef, error) {
	return decodeRow[contract.BrokerAccountRef](s.db.QueryRowContext(ctx, s.q(`SELECT doc FROM {s}.accounts WHERE id = $1`), id), "account")
}

// ListAccounts implements Store.
func (s *SQL) ListAccounts(ctx context.Context) ([]contract.BrokerAccountRef, error) {
	rows, err := s.db.QueryContext(ctx, s.q(`SELECT doc FROM {s}.accounts ORDER BY id`))
	return decodeRows[contract.BrokerAccountRef](rows, err, "accounts")
}

// CreateSession implements Store.
func (s *SQL) CreateSession(ctx context.Context, ses contract.AuthSession) error {
	if err := ses.Validate(); err != nil {
		return err
	}
	if err := checkMode(s.mode, "session", ses.ID, ses.Mode); err != nil {
		return err
	}
	doc, err := encode(ses)
	if err != nil {
		return err
	}
	_, err = s.db.ExecContext(ctx, s.q(`INSERT INTO {s}.sessions (id, state_sha256, nonce_sha256, status, expires_at, doc) VALUES ($1, $2, $3, $4, $5, $6::jsonb)`),
		ses.ID, ses.StateSHA256, ses.NonceSHA256, string(ses.Status), ses.ExpiresAt.UTC(), doc)
	return sqlErr(err, "create session")
}

// GetSessionByState implements Store.
func (s *SQL) GetSessionByState(ctx context.Context, sum string) (contract.AuthSession, error) {
	return decodeRow[contract.AuthSession](s.db.QueryRowContext(ctx, s.q(`SELECT doc FROM {s}.sessions WHERE state_sha256 = $1`), sum), "session")
}

// GetSessionByNonce implements Store.
func (s *SQL) GetSessionByNonce(ctx context.Context, sum string) (contract.AuthSession, error) {
	return decodeRow[contract.AuthSession](s.db.QueryRowContext(ctx, s.q(`SELECT doc FROM {s}.sessions WHERE nonce_sha256 = $1`), sum), "session")
}

// FinishSession implements Store. The row lock makes the pending check and
// the update one atomic step, which is what makes a callback single use.
func (s *SQL) FinishSession(ctx context.Context, id string, to contract.SessionStatus, at time.Time) (bool, error) {
	if to == contract.SessionPending {
		return false, contract.Errorf(contract.CodeInvalidInput, "store: a session cannot be finished as pending")
	}
	changed := false
	err := s.inTx(ctx, "finish session", func(tx *sql.Tx) error {
		ses, err := decodeRow[contract.AuthSession](tx.QueryRowContext(ctx, s.q(`SELECT doc FROM {s}.sessions WHERE id = $1 FOR UPDATE`), id), "session")
		if err != nil {
			return err
		}
		if ses.Status != contract.SessionPending {
			return nil
		}
		ses.Status, ses.FinishedAt = to, &at
		doc, err := encode(ses)
		if err != nil {
			return err
		}
		if _, err := tx.ExecContext(ctx, s.q(`UPDATE {s}.sessions SET status = $2, doc = $3::jsonb WHERE id = $1`), id, string(to), doc); err != nil {
			return sqlErr(err, "finish session")
		}
		changed = true
		return nil
	})
	if err != nil {
		return false, err
	}
	return changed, nil
}

// CountPendingSessions implements Store.
func (s *SQL) CountPendingSessions(ctx context.Context, now time.Time) (int, error) {
	var n int
	err := s.db.QueryRowContext(ctx, s.q(`SELECT count(*) FROM {s}.sessions WHERE status = 'pending' AND expires_at > $1`), now.UTC()).Scan(&n)
	return n, sqlErr(err, "count sessions")
}

// PruneSessions implements Store.
func (s *SQL) PruneSessions(ctx context.Context, before time.Time) (int, error) {
	res, err := s.db.ExecContext(ctx, s.q(`DELETE FROM {s}.sessions WHERE expires_at < $1`), before.UTC())
	if err != nil {
		return 0, sqlErr(err, "prune sessions")
	}
	n, err := res.RowsAffected()
	return int(n), sqlErr(err, "prune sessions")
}

// PutToken implements Store.
func (s *SQL) PutToken(ctx context.Context, t contract.TokenMetadata) error {
	if err := t.Validate(); err != nil {
		return err
	}
	if err := checkMode(s.mode, "token", t.ID, t.Mode); err != nil {
		return err
	}
	doc, err := encode(t)
	if err != nil {
		return err
	}
	return s.inTx(ctx, "put token", func(tx *sql.Tx) error {
		var maxGen int
		if err := tx.QueryRowContext(ctx, s.q(`SELECT COALESCE(MAX(generation), 0) FROM {s}.tokens WHERE account_ref_id = $1`), t.AccountRefID).Scan(&maxGen); err != nil {
			return sqlErr(err, "read token generation")
		}
		if maxGen >= t.Generation {
			return contract.Errorf(contract.CodeConflict, "store: token generation must increase")
		}
		_, err := tx.ExecContext(ctx, s.q(`INSERT INTO {s}.tokens (id, account_ref_id, generation, status, doc) VALUES ($1, $2, $3, $4, $5::jsonb)`),
			t.ID, t.AccountRefID, t.Generation, string(t.Status), doc)
		return sqlErr(err, "put token")
	})
}

// GetToken implements Store.
func (s *SQL) GetToken(ctx context.Context, id string) (contract.TokenMetadata, error) {
	return decodeRow[contract.TokenMetadata](s.db.QueryRowContext(ctx, s.q(`SELECT doc FROM {s}.tokens WHERE id = $1`), id), "token")
}

// CurrentToken implements Store.
func (s *SQL) CurrentToken(ctx context.Context, accountRefID string) (contract.TokenMetadata, error) {
	return decodeRow[contract.TokenMetadata](s.db.QueryRowContext(ctx,
		s.q(`SELECT doc FROM {s}.tokens WHERE account_ref_id = $1 ORDER BY generation DESC LIMIT 1`), accountRefID), "token")
}

// ListTokens implements Store.
func (s *SQL) ListTokens(ctx context.Context) ([]contract.TokenMetadata, error) {
	rows, err := s.db.QueryContext(ctx, s.q(`SELECT doc FROM {s}.tokens ORDER BY account_ref_id, generation`))
	return decodeRows[contract.TokenMetadata](rows, err, "tokens")
}

// TransitionToken implements Store.
func (s *SQL) TransitionToken(ctx context.Context, id string, from []contract.TokenStatus, tr TokenTransition) (bool, error) {
	changed := false
	err := s.inTx(ctx, "transition token", func(tx *sql.Tx) error {
		t, err := decodeRow[contract.TokenMetadata](tx.QueryRowContext(ctx, s.q(`SELECT doc FROM {s}.tokens WHERE id = $1 FOR UPDATE`), id), "token")
		if err != nil {
			return err
		}
		ok := false
		for _, f := range from {
			if f == t.Status {
				ok = true
			}
		}
		if !ok {
			return nil
		}
		at := tr.At
		t.Status, t.StatusChangedAt, t.StatusReason = tr.To, &at, tr.Reason
		if tr.BrokerRevocation != "" {
			t.BrokerRevocation = tr.BrokerRevocation
		}
		doc, err := encode(t)
		if err != nil {
			return err
		}
		if _, err := tx.ExecContext(ctx, s.q(`UPDATE {s}.tokens SET status = $2, doc = $3::jsonb WHERE id = $1`), id, string(tr.To), doc); err != nil {
			return sqlErr(err, "transition token")
		}
		changed = true
		return nil
	})
	if err != nil {
		return false, err
	}
	return changed, nil
}

// PutHandle implements Store.
func (s *SQL) PutHandle(ctx context.Context, h contract.ScopedHandle) error {
	if err := h.Validate(); err != nil {
		return err
	}
	if err := checkMode(s.mode, "handle", h.ID, h.Mode); err != nil {
		return err
	}
	doc, err := encode(h)
	if err != nil {
		return err
	}
	_, err = s.db.ExecContext(ctx, s.q(`INSERT INTO {s}.handles (id, account_ref_id, status, created_at, doc) VALUES ($1, $2, $3, $4, $5::jsonb)`),
		h.ID, h.AccountRefID, string(h.Status), h.CreatedAt.UTC(), doc)
	return sqlErr(err, "put handle")
}

// GetHandle implements Store.
func (s *SQL) GetHandle(ctx context.Context, id string) (contract.ScopedHandle, error) {
	return decodeRow[contract.ScopedHandle](s.db.QueryRowContext(ctx, s.q(`SELECT doc FROM {s}.handles WHERE id = $1`), id), "handle")
}

// ListHandles implements Store.
func (s *SQL) ListHandles(ctx context.Context, accountRefID string) ([]contract.ScopedHandle, error) {
	rows, err := s.db.QueryContext(ctx, s.q(`SELECT doc FROM {s}.handles WHERE $1 = '' OR account_ref_id = $1 ORDER BY created_at, id`), accountRefID)
	return decodeRows[contract.ScopedHandle](rows, err, "handles")
}

func (s *SQL) revokeHandles(ctx context.Context, where string, arg string, at time.Time, reason string, mustExist bool) (int, error) {
	n := 0
	err := s.inTx(ctx, "revoke handle", func(tx *sql.Tx) error {
		rows, err := tx.QueryContext(ctx, s.q(`SELECT doc FROM {s}.handles WHERE `+where+` ORDER BY id FOR UPDATE`), arg)
		hs, err := decodeRows[contract.ScopedHandle](rows, err, "handles")
		if err != nil {
			return err
		}
		if mustExist && len(hs) == 0 {
			return ErrNotFound
		}
		for _, h := range hs {
			if h.Status != contract.HandleActive {
				continue
			}
			when := at
			h.Status, h.RevokedAt, h.RevokedReason = contract.HandleRevoked, &when, reason
			doc, err := encode(h)
			if err != nil {
				return err
			}
			if _, err := tx.ExecContext(ctx, s.q(`UPDATE {s}.handles SET status = $2, doc = $3::jsonb WHERE id = $1`), h.ID, string(h.Status), doc); err != nil {
				return sqlErr(err, "revoke handle")
			}
			n++
		}
		return nil
	})
	if err != nil {
		return 0, err
	}
	return n, nil
}

// RevokeHandle implements Store.
func (s *SQL) RevokeHandle(ctx context.Context, id string, at time.Time, reason string) (bool, error) {
	n, err := s.revokeHandles(ctx, `id = $1`, id, at, reason, true)
	return n > 0, err
}

// RevokeHandlesForAccount implements Store.
func (s *SQL) RevokeHandlesForAccount(ctx context.Context, accountRefID string, at time.Time, reason string) (int, error) {
	return s.revokeHandles(ctx, `account_ref_id = $1`, accountRefID, at, reason, false)
}

// PutCapabilitySnapshot implements Store.
func (s *SQL) PutCapabilitySnapshot(ctx context.Context, c contract.CapabilitySnapshot) error {
	if err := c.Validate(); err != nil {
		return err
	}
	if err := checkMode(s.mode, "capability snapshot", c.ID, c.Mode); err != nil {
		return err
	}
	doc, err := encode(c)
	if err != nil {
		return err
	}
	return s.inTx(ctx, "put capability snapshot", func(tx *sql.Tx) error {
		if _, err := tx.ExecContext(ctx, s.q(`INSERT INTO {s}.capability_snapshots (id, account_ref_id, observed_at, doc) VALUES ($1, $2, $3, $4::jsonb)
			ON CONFLICT (id) DO UPDATE SET account_ref_id = EXCLUDED.account_ref_id, observed_at = EXCLUDED.observed_at, doc = EXCLUDED.doc`),
			c.ID, c.AccountRefID, c.ObservedAt.UTC(), doc); err != nil {
			return sqlErr(err, "put capability snapshot")
		}
		_, err := tx.ExecContext(ctx, s.q(`DELETE FROM {s}.capability_snapshots WHERE account_ref_id = $1 AND id NOT IN (
			SELECT id FROM {s}.capability_snapshots WHERE account_ref_id = $1 ORDER BY observed_at DESC, seq DESC LIMIT $2)`), c.AccountRefID, snapshotsKept)
		return sqlErr(err, "trim capability snapshots")
	})
}

// LatestCapabilitySnapshot implements Store.
func (s *SQL) LatestCapabilitySnapshot(ctx context.Context, accountRefID string) (contract.CapabilitySnapshot, error) {
	return decodeRow[contract.CapabilitySnapshot](s.db.QueryRowContext(ctx,
		s.q(`SELECT doc FROM {s}.capability_snapshots WHERE account_ref_id = $1 ORDER BY observed_at DESC, seq DESC LIMIT 1`), accountRefID), "capability snapshot")
}

// DeleteCapabilitySnapshots implements Store.
func (s *SQL) DeleteCapabilitySnapshots(ctx context.Context, accountRefID string) error {
	_, err := s.db.ExecContext(ctx, s.q(`DELETE FROM {s}.capability_snapshots WHERE account_ref_id = $1`), accountRefID)
	return sqlErr(err, "delete capability snapshots")
}

// PutStaticIPAttestation implements Store.
func (s *SQL) PutStaticIPAttestation(ctx context.Context, accountRefID string, e contract.StaticIPEvidence) error {
	doc, err := encode(e)
	if err != nil {
		return err
	}
	_, err = s.db.ExecContext(ctx, s.q(`INSERT INTO {s}.static_ip_attestations (account_ref_id, doc) VALUES ($1, $2::jsonb)
		ON CONFLICT (account_ref_id) DO UPDATE SET doc = EXCLUDED.doc`), accountRefID, doc)
	return sqlErr(err, "put static-IP attestation")
}

// GetStaticIPAttestation implements Store.
func (s *SQL) GetStaticIPAttestation(ctx context.Context, accountRefID string) (contract.StaticIPEvidence, error) {
	return decodeRow[contract.StaticIPEvidence](s.db.QueryRowContext(ctx,
		s.q(`SELECT doc FROM {s}.static_ip_attestations WHERE account_ref_id = $1`), accountRefID), "static-IP attestation")
}

// AppendAudit implements Store.
func (s *SQL) AppendAudit(ctx context.Context, e contract.AuditEvent) (contract.AuditEvent, error) {
	e = CloneAudit(e)
	e.SchemaVersion = contract.SchemaAuditEvent
	e.Seq = 0
	doc, err := encode(e)
	if err != nil {
		return contract.AuditEvent{}, err
	}
	err = s.db.QueryRowContext(ctx, s.q(`INSERT INTO {s}.audit (doc) VALUES ($1::jsonb) RETURNING seq`), doc).Scan(&e.Seq)
	if err != nil {
		return contract.AuditEvent{}, sqlErr(err, "append audit event")
	}
	return e, nil
}

// ListAudit implements Store.
func (s *SQL) ListAudit(ctx context.Context, afterSeq int64, limit int) ([]contract.AuditEvent, error) {
	if limit <= 0 {
		limit = 1 << 30
	}
	rows, err := s.db.QueryContext(ctx, s.q(`SELECT seq, doc FROM {s}.audit WHERE seq > $1 ORDER BY seq LIMIT $2`), afterSeq, limit)
	if err != nil {
		return nil, sqlErr(err, "list audit events")
	}
	defer rows.Close()
	out := []contract.AuditEvent{}
	for rows.Next() {
		var seq int64
		var raw []byte
		if err := rows.Scan(&seq, &raw); err != nil {
			return nil, sqlErr(err, "list audit events")
		}
		var e contract.AuditEvent
		if err := json.Unmarshal(raw, &e); err != nil {
			return nil, contract.Wrap(contract.CodeInternal, err, "store: stored audit event is corrupt")
		}
		e.Seq = seq
		out = append(out, e)
	}
	return out, sqlErr(rows.Err(), "list audit events")
}
