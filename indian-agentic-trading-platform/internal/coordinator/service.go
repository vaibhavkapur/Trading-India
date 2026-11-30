// Package coordinator is the flagship's deterministic execution coordinator:
// preview, approval, atomic reservation + outbox, paper dispatch, exactly-once
// fill application and ledger projection. It contains no LLM and no order
// transport other than the adapters of the single paper execution path.
package coordinator

import (
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/adapter"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/mode"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/scenario"
)

// Component names (adapter directories).
const (
	cInstrument = "instrument-master-service"
	cAuth       = "broker-authentication-gateway"
	cMarket     = "market-data-aggregator"
	cReplay     = "tick-data-replay-engine"
	cMCP        = "multi-broker-mcp-gateway"
	cRouter     = "smart-order-router"
	cCompliance = "sebi-algo-compliance-engine"
	cRisk       = "cross-broker-portfolio-risk"
	cFees       = "trading-tax-cost-engine"
	cAgent      = "agentic-trading-platform"
	cTerminal   = "trading-terminal"
	cOMS        = "order-management-system"
	cGateway    = "multi-broker-trading-gateway"
	cPaper      = "paper-trading-platform"
	cRecon      = "trade-settlement-reconciliation"
)

// Config holds coordinator settings that are not part of the scenario.
type Config struct {
	// CrossBrokerCoverage decides what happens when a consolidated cross-broker
	// limit cannot be evaluated because some account's data is incomplete.
	// "required" (default) rejects the proposal. "disclose" evaluates the limit
	// over the covered accounts only, labels the result as partial on the
	// proposal, and never reports the consolidated limit as passed.
	CrossBrokerCoverage string
	WorkerID            string
	LeaseTTL            time.Duration
	CommandTTL          time.Duration // virtual-time validity of an authorised command
	ApprovalKeyID       string
}

// Service is the coordinator.
type Service struct {
	DB   *pgxpool.Pool
	Ad   adapter.Caller
	Mode mode.Mode
	Sc   *scenario.Scenario
	Cfg  Config
	Log  *slog.Logger
	key  []byte
	// idem bounds concurrent idempotent operations: each holds one pooled connection
	// for its key lock and needs more for its own work, so they must not exhaust the pool.
	idem chan struct{}
}

// New builds a Service. key signs approval receipts and authorised commands.
func New(db *pgxpool.Pool, ad adapter.Caller, m mode.Mode, sc *scenario.Scenario, key []byte, cfg Config) (*Service, error) {
	if !m.AllowsSimulatedOrders() || m.AllowsBrokerWrites() {
		return nil, fmt.Errorf("coordinator: mode %s cannot run the paper execution path", m)
	}
	if len(key) < 32 {
		return nil, errors.New("coordinator: approval key must be at least 32 bytes")
	}
	if cfg.CrossBrokerCoverage == "" {
		cfg.CrossBrokerCoverage = "required"
	}
	if cfg.CrossBrokerCoverage != "required" && cfg.CrossBrokerCoverage != "disclose" {
		return nil, fmt.Errorf("coordinator: unknown cross-broker coverage policy %q", cfg.CrossBrokerCoverage)
	}
	if cfg.WorkerID == "" {
		cfg.WorkerID = "coordinator-" + randHex(4)
	}
	if cfg.LeaseTTL == 0 {
		cfg.LeaseTTL = 30 * time.Second
	}
	if cfg.CommandTTL == 0 {
		cfg.CommandTTL = 10 * time.Minute
	}
	if cfg.ApprovalKeyID == "" {
		cfg.ApprovalKeyID = "approval-key-1"
	}
	return &Service{DB: db, Ad: ad, Mode: m, Sc: sc, Cfg: cfg, Log: slog.Default(), key: key, idem: make(chan struct{}, 8)}, nil
}

// Principal is the authenticated caller, established by the BFF.
type Principal struct {
	UserID      string   `json:"user_id"`
	WorkspaceID string   `json:"workspace_id"`
	Roles       []string `json:"roles"`
}

// Has reports whether the principal holds a role.
func (p Principal) Has(role string) bool {
	for _, r := range p.Roles {
		if r == role {
			return true
		}
	}
	return false
}

// APIError is an error with an HTTP status and a stable code.
type APIError struct {
	Status  int    `json:"-"`
	Code    string `json:"code"`
	Message string `json:"message"`
	Detail  any    `json:"detail,omitempty"`
}

func (e *APIError) Error() string { return e.Code + ": " + e.Message }

func apiErr(status int, code, format string, args ...any) *APIError {
	return &APIError{Status: status, Code: code, Message: fmt.Sprintf(format, args...)}
}

// Common errors.
var (
	errNotFound = &APIError{Status: 404, Code: "NOT_FOUND", Message: "not found"}
)

func randHex(n int) string {
	b := make([]byte, n)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return hex.EncodeToString(b)
}

func newID(prefix string) string { return prefix + "_" + randHex(10) }

func utc(t time.Time) string { return t.UTC().Format("2006-01-02T15:04:05.000Z") }

// sign returns the HMAC-SHA256 of the canonical form of v.
func (s *Service) sign(v any) (string, error) {
	c, err := canon.Marshal(v)
	if err != nil {
		return "", err
	}
	m := hmac.New(sha256.New, s.key)
	m.Write(c)
	return hex.EncodeToString(m.Sum(nil)), nil
}

// verify checks a signature produced by sign over the document with its
// "signature" field removed.
func (s *Service) verify(doc []byte) error {
	var m map[string]any
	dec := json.NewDecoder(bytesReader(doc))
	dec.UseNumber()
	if err := dec.Decode(&m); err != nil {
		return err
	}
	sig, _ := m["signature"].(string)
	delete(m, "signature")
	want, err := s.sign(m)
	if err != nil {
		return err
	}
	if !hmac.Equal([]byte(sig), []byte(want)) {
		return errors.New("signature does not verify")
	}
	return nil
}

// Platform is the singleton platform state row.
type Platform struct {
	Mode           string     `json:"mode"`
	ScenarioID     string     `json:"scenario_id"`
	ScenarioHash   string     `json:"scenario_hash"`
	VirtualNow     time.Time  `json:"virtual_now"`
	MarketCursor   int64      `json:"market_cursor"`
	KillSwitch     bool       `json:"kill_switch"`
	KillReason     *string    `json:"kill_reason"`
	KillActor      *string    `json:"kill_actor"`
	KillChangedAt  *time.Time `json:"kill_changed_at"`
	PolicyRevision string     `json:"policy_revision"`
	FeeRevision    string     `json:"fee_revision"`
}

type querier interface {
	QueryRow(ctx context.Context, sql string, args ...any) pgx.Row
	Query(ctx context.Context, sql string, args ...any) (pgx.Rows, error)
}

func (s *Service) platform(ctx context.Context, q querier) (Platform, error) {
	var p Platform
	err := q.QueryRow(ctx, `SELECT mode, scenario_id, scenario_hash, virtual_now, market_cursor, kill_switch, kill_reason, kill_actor,
		kill_changed_at, policy_revision, fee_revision FROM operations.platform`).Scan(&p.Mode, &p.ScenarioID, &p.ScenarioHash, &p.VirtualNow,
		&p.MarketCursor, &p.KillSwitch, &p.KillReason, &p.KillActor, &p.KillChangedAt, &p.PolicyRevision, &p.FeeRevision)
	if err != nil {
		return p, err
	}
	if err := s.Mode.Check(p.Mode); err != nil {
		return p, err
	}
	p.VirtualNow = p.VirtualNow.UTC()
	return p, nil
}

// Platform returns the platform state.
func (s *Service) Platform(ctx context.Context) (Platform, error) { return s.platform(ctx, s.DB) }

// Now is the platform's virtual clock.
func (s *Service) Now(ctx context.Context) (time.Time, error) {
	p, err := s.platform(ctx, s.DB)
	return p.VirtualNow, err
}

// inTx runs f in a transaction.
func (s *Service) inTx(ctx context.Context, f func(tx pgx.Tx) error) error {
	tx, err := s.DB.Begin(ctx)
	if err != nil {
		return err
	}
	if err := f(tx); err != nil {
		_ = tx.Rollback(ctx)
		return err
	}
	return tx.Commit(ctx)
}

type execer interface {
	Exec(ctx context.Context, sql string, args ...any) (pgconnCommandTag, error)
}

// emit appends a platform.event/v1 to the workspace's resumable event stream.
func (s *Service) emit(ctx context.Context, tx pgx.Tx, workspace, eventType, correlation string, occurred time.Time, component string, payload any) error {
	doc := map[string]any{
		"schema_version": contracts.Event, "event_id": newID("evt"), "event_type": eventType, "mode": string(s.Mode),
		"workspace_id": workspace, "scenario_id": s.Sc.Manifest.ScenarioID, "correlation_id": correlation, "causation_id": nil,
		"occurred_at": utc(occurred), "received_at": utc(occurred),
		"source":      map[string]any{"component": component, "broker": nil, "native_schema": nil},
		"data_rights": "synthetic", "payload": payload,
	}
	if err := contracts.ValidateValue(contracts.Event, doc); err != nil {
		return err
	}
	_, err := tx.Exec(ctx, "INSERT INTO operations.events (workspace_id, doc) VALUES ($1,$2)", workspace, doc)
	return err
}

// audit appends a hash-chained audit event. detail must contain ids and
// aliases only: never a token, secret or raw account identifier.
func (s *Service) audit(ctx context.Context, tx pgx.Tx, workspace, correlation, actor, action, outcome string, at time.Time, detail map[string]any) error {
	if detail == nil {
		detail = map[string]any{}
	}
	if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(hashtext('audit:' || $1))", workspace); err != nil {
		return err
	}
	prev := "sha256:" + hex.EncodeToString(make([]byte, 32))
	err := tx.QueryRow(ctx, "SELECT hash FROM operations.audit_events WHERE workspace_id=$1 ORDER BY seq DESC LIMIT 1", workspace).Scan(&prev)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return err
	}
	body := map[string]any{"prev_hash": prev, "workspace_id": workspace, "correlation_id": correlation, "actor": actor, "action": action,
		"outcome": outcome, "occurred_at": utc(at), "detail": detail}
	h, err := canon.HashValue(body)
	if err != nil {
		return fmt.Errorf("audit detail is not canonical: %w", err)
	}
	_, err = tx.Exec(ctx, `INSERT INTO operations.audit_events (workspace_id, correlation_id, actor, action, outcome, detail, occurred_at, prev_hash, hash)
		VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)`, workspace, correlation, actor, action, outcome, detail, at, prev, h)
	return err
}

// evidenceRef builds a platform evidence_ref from an adapter call.
func evidenceRef(ev adapter.Evidence) map[string]any {
	var hash any
	if ev.OutputHash != "" {
		hash = ev.OutputHash
	}
	return map[string]any{"kind": "adapter_call", "id": ev.Component + "." + ev.Op + "@" + ev.ComponentRevision, "hash": hash}
}
