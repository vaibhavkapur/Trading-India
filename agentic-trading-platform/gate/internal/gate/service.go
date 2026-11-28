// Package gate is the deterministic final gate between an agent and the
// paper venue. It is the system of record for proposals, policy decisions,
// approvals and executions, and the only component able to place an order.
package gate

import (
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"path/filepath"
	"regexp"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/approval"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/audit"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/clock"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/metrics"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/policy"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/store"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/venue"
)

// Scopes. A principal can do only what its scopes name.
const (
	ScopeMarketRead       = "market:read"
	ScopePortfolioRead    = "portfolio:read"
	ScopeProposalRegister = "proposal:register"
	ScopeProposalRead     = "proposal:read"
	ScopeApprovalGrant    = "approval:grant"
	ScopeExecutionSubmit  = "execution:submit"
	ScopeAuditAppend      = "audit:append"
	ScopeAuditRead        = "audit:read"
	ScopeKillSwitch       = "killswitch:set"
	ScopeFixtureAdmin     = "fixture:admin"
)

// Principal kinds.
const (
	KindAgent = "agent"
	KindHuman = "human"
	KindAdmin = "admin"
)

// Principal is an authenticated caller. UserID and AccountID say whom the
// caller acts for; they come from the credential, never from a request body.
type Principal struct {
	ID        string
	Kind      string
	UserID    string
	AccountID string
	Scopes    map[string]bool
}

// AgentScopes is everything the agent credential can do. It deliberately
// has no approval:grant and no execution:submit.
func AgentScopes() map[string]bool {
	return map[string]bool{
		ScopeMarketRead: true, ScopePortfolioRead: true, ScopeProposalRegister: true,
		ScopeProposalRead: true, ScopeAuditAppend: true, ScopeAuditRead: true,
	}
}

// ApproverScopes is what the account owner can do.
func ApproverScopes() map[string]bool {
	return map[string]bool{
		ScopeMarketRead: true, ScopePortfolioRead: true, ScopeProposalRead: true,
		ScopeApprovalGrant: true, ScopeExecutionSubmit: true, ScopeAuditRead: true, ScopeKillSwitch: true,
	}
}

// AdminScopes is what the fixture operator can do.
func AdminScopes() map[string]bool {
	return map[string]bool{
		ScopeFixtureAdmin: true, ScopeKillSwitch: true, ScopeAuditRead: true, ScopeProposalRead: true,
		ScopeMarketRead: true, ScopePortfolioRead: true,
	}
}

// Options configures a Service.
type Options struct {
	Mode           string
	DataDir        string
	FixturesDir    string
	Bundle         *policy.Bundle
	Fees           *policy.FeeSchedule
	Clock          clock.Clock
	FixtureClock   *clock.Fixture // nil when the clock cannot be advanced
	ApprovalSecret []byte
	Metrics        *metrics.Registry
	Logger         *slog.Logger
}

type proposalRecord struct {
	Proposal     contract.OrderProposal    `json:"proposal"`
	Status       string                    `json:"status"`
	Decisions    []contract.PolicyDecision `json:"decisions"`
	ApprovalID   string                    `json:"approval_id,omitempty"`
	ExecutionID  string                    `json:"execution_id,omitempty"`
	SupersededBy string                    `json:"superseded_by,omitempty"`
	RegisteredAt time.Time                 `json:"registered_at"`
}

type state struct {
	SchemaVersion string                              `json:"schema_version"`
	Counters      map[string]int64                    `json:"counters"`
	Proposals     map[string]*proposalRecord          `json:"proposals"`
	ProposalOrder []string                            `json:"proposal_order"`
	Approvals     map[string]*contract.Approval       `json:"approvals"`
	Executions    map[string]*contract.PaperExecution `json:"executions"`
	KillSwitch    bool                                `json:"kill_switch"`
	ClockOffsetMs int64                               `json:"clock_offset_ms"`
	Venue         venue.State                         `json:"venue"`
	// AuditSeq and AuditHead anchor the audit log, so a log truncated behind
	// the gate's back is detected at start-up.
	AuditSeq  int64  `json:"audit_seq"`
	AuditHead string `json:"audit_head"`
}

func newState() state {
	return state{
		SchemaVersion: contract.SchemaVersion,
		Counters:      map[string]int64{},
		Proposals:     map[string]*proposalRecord{},
		ProposalOrder: []string{},
		Approvals:     map[string]*contract.Approval{},
		Executions:    map[string]*contract.PaperExecution{},
	}
}

// ProposalView is what the API returns for a proposal.
type ProposalView struct {
	Proposal     contract.OrderProposal    `json:"proposal"`
	Status       string                    `json:"status"`
	Decision     *contract.PolicyDecision  `json:"decision"`
	Decisions    []contract.PolicyDecision `json:"decisions"`
	Approval     *contract.Approval        `json:"approval"`
	Execution    *contract.PaperExecution  `json:"execution"`
	SupersededBy string                    `json:"superseded_by,omitempty"`
	RegisteredAt time.Time                 `json:"registered_at"`
}

// DecideRequest is a human decision on a proposal.
type DecideRequest struct {
	ProposalID string `json:"proposal_id"`
	TermsHash  string `json:"terms_hash"`
	Decision   string `json:"decision"`
}

// DecideResponse carries the approval and, once only, its redemption token.
type DecideResponse struct {
	Approval      contract.Approval `json:"approval"`
	ApprovalToken *string           `json:"approval_token"`
	Proposal      ProposalView      `json:"proposal"`
}

// ExecuteRequest redeems an approval for exactly one order.
type ExecuteRequest struct {
	ProposalID    string `json:"proposal_id"`
	ApprovalToken string `json:"approval_token"`
	TermsHash     string `json:"terms_hash"`
}

// AgentEvent is an audit event the agent asks the gate to record.
type AgentEvent struct {
	CorrelationID string          `json:"correlation_id"`
	ProposalID    string          `json:"proposal_id,omitempty"`
	Type          string          `json:"type"`
	Payload       json.RawMessage `json:"payload"`
}

// Health is the operational status of the gate.
type Health struct {
	Status         string             `json:"status"`
	DegradedReason string             `json:"degraded_reason,omitempty"`
	Mode           string             `json:"mode"`
	Environment    string             `json:"environment"`
	Now            time.Time          `json:"now"`
	ClockKind      string             `json:"clock_kind"`
	KillSwitch     bool               `json:"kill_switch"`
	PolicyID       string             `json:"policy_id"`
	PolicyVersion  string             `json:"policy_version"`
	PolicyHash     string             `json:"policy_hash"`
	FeeSchedule    string             `json:"fee_schedule"`
	Audit          audit.VerifyResult `json:"audit"`
	Proposals      int                `json:"proposals"`
	Approvals      int                `json:"approvals"`
	Executions     int                `json:"executions"`
	Faults         venue.Faults       `json:"faults"`
}

// Service is safe for concurrent use. One mutex serialises every state
// change, which is what makes approval consumption atomic.
type Service struct {
	mu sync.Mutex

	mode      string
	bundle    *policy.Bundle
	fees      *policy.FeeSchedule
	clk       clock.Clock
	fixture   *clock.Fixture
	venue     *venue.Venue
	approvals *approval.Service
	audit     *audit.Log
	metrics   *metrics.Registry
	log       *slog.Logger

	statePath string
	st        state
	// degraded, when set, is the error code that makes the gate refuse writes.
	degraded       string
	degradedReason string

	// beforeDispatch is a test seam that runs after an approval is durably
	// consumed and before the order write. Returning an error simulates a
	// crash at the most dangerous point.
	beforeDispatch func() error
}

var agentEventType = regexp.MustCompile(`^agent\.[a-z0-9_]+(\.[a-z0-9_]+){0,3}$`)

const maxAgentPayload = 256 * 1024

// New opens the data directory, restores state and verifies the audit chain.
// A broken chain does not stop the gate from starting, but it starts closed:
// reads work for diagnosis and every write is refused.
func New(opts Options) (*Service, error) {
	if opts.Mode != contract.ModeFixture {
		return nil, fmt.Errorf("mode %q is not implemented: this build runs fixture mode only", opts.Mode)
	}
	if opts.Bundle == nil || opts.Fees == nil || opts.Clock == nil || opts.Metrics == nil {
		return nil, errors.New("gate: bundle, fees, clock and metrics are required")
	}
	if opts.Logger == nil {
		opts.Logger = slog.New(slog.NewJSONHandler(os.Stderr, nil))
	}
	if err := os.MkdirAll(opts.DataDir, 0o700); err != nil {
		return nil, fmt.Errorf("create data dir: %w", err)
	}
	approvals, err := approval.NewService(opts.ApprovalSecret)
	if err != nil {
		return nil, err
	}
	s := &Service{
		mode: opts.Mode, bundle: opts.Bundle, fees: opts.Fees, clk: opts.Clock, fixture: opts.FixtureClock,
		approvals: approvals, metrics: opts.Metrics, log: opts.Logger,
		statePath: filepath.Join(opts.DataDir, "state.json"),
		st:        newState(),
	}
	s.describeMetrics()

	found, err := store.Load(s.statePath, &s.st)
	if err != nil {
		return nil, fmt.Errorf("load state: %w", err)
	}
	if found && s.st.SchemaVersion != contract.SchemaVersion {
		return nil, fmt.Errorf("state schema_version %q is not supported", s.st.SchemaVersion)
	}
	if s.fixture != nil && found {
		s.fixture.SetOffset(time.Duration(s.st.ClockOffsetMs) * time.Millisecond)
	}

	v, err := venue.New(venue.Config{
		Clock:       opts.Clock,
		FixturesDir: opts.FixturesDir,
		TradingDate: opts.Bundle.TradingDate,
		Charges: func(at time.Time, exchange, product, side string, turnover int64) *int64 {
			est := opts.Fees.Estimate(opts.Bundle.TradingDate(at), exchange, product, side, turnover)
			if est == nil {
				return nil
			}
			return &est.TotalPaise
		},
	})
	if err != nil {
		return nil, err
	}
	if found {
		v.Restore(s.st.Venue)
	}
	s.venue = v

	log, res, err := audit.Open(filepath.Join(opts.DataDir, "audit.jsonl"))
	if log == nil {
		return nil, fmt.Errorf("open audit log: %w", err)
	}
	s.audit = log
	switch {
	case err != nil:
		s.degrade(contract.CodeAuditChainBroken, err.Error())
	case int64(res.Events) < s.st.AuditSeq:
		s.degrade(contract.CodeAuditChainBroken, fmt.Sprintf(
			"audit log holds %d events but state was saved after event %d: the log was truncated", res.Events, s.st.AuditSeq))
	case s.st.AuditSeq > 0:
		if anchored, _ := log.HashAt(s.st.AuditSeq); anchored != s.st.AuditHead {
			s.degrade(contract.CodeAuditChainBroken, "audit log does not match the head hash recorded in state")
		}
	}
	return s, nil
}

// Close releases the audit log.
func (s *Service) Close() error { return s.audit.Close() }

func (s *Service) describeMetrics() {
	m := s.metrics
	m.Describe("gate_proposals_total", "counter", "Proposals received, by pre-approval result.")
	m.Describe("gate_policy_violations_total", "counter", "Failed policy checks, by code and stage.")
	m.Describe("gate_policy_evaluation_seconds", "histogram", "Time to gather inputs and evaluate the policy.")
	m.Describe("gate_quote_age_seconds", "histogram", "Age of the quote used by a policy evaluation.")
	m.Describe("gate_approvals_total", "counter", "Human decisions recorded, by decision.")
	m.Describe("gate_execution_denials_total", "counter", "Execution requests refused, by code.")
	m.Describe("gate_approval_replays_blocked_total", "counter", "Attempts to reuse a consumed approval.")
	m.Describe("gate_executions_total", "counter", "Orders dispatched to the paper venue, by outcome.")
	m.Describe("gate_reconciliations_total", "counter", "Unknown outcomes resolved by a status read, by result.")
	m.Describe("gate_auth_denied_total", "counter", "Requests refused for lacking a scope, by scope and principal kind.")
	m.Describe("gate_degraded", "gauge", "1 when the gate is refusing writes.")
	m.Set("gate_degraded", 0)
}

func (s *Service) degrade(code, reason string) {
	s.degraded, s.degradedReason = code, reason
	s.metrics.Set("gate_degraded", 1)
	s.log.Error("gate is refusing writes", "code", code, "reason", reason)
}

func (s *Service) writable() *contract.Error {
	if s.degraded == "" {
		return nil
	}
	return contract.E(http.StatusServiceUnavailable, s.degraded,
		"the gate is refusing writes: %s", s.degradedReason)
}

func (s *Service) nextID(prefix string) string {
	s.st.Counters[prefix]++
	return fmt.Sprintf("%s_%06d", prefix, s.st.Counters[prefix])
}

type pendingEvent struct {
	correlationID, proposalID, actor, typ string
	payload                               any
}

// commit makes a change durable and then records it. State is saved first
// because the saved state is what blocks an approval replay after a crash.
// If either step fails the gate stops accepting writes: it never continues
// with state it could not persist or actions it could not record.
func (s *Service) commit(now time.Time, events ...pendingEvent) *contract.Error {
	s.st.Venue = s.venue.Snapshot()
	if s.fixture != nil {
		s.st.ClockOffsetMs = s.fixture.Offset().Milliseconds()
	}
	s.st.AuditSeq, s.st.AuditHead = s.audit.Head()
	if err := store.Save(s.statePath, &s.st); err != nil {
		s.degrade(contract.CodeStatePersist, err.Error())
		return contract.E(http.StatusServiceUnavailable, contract.CodeStatePersist, "state could not be saved; nothing further will be attempted")
	}
	for _, ev := range events {
		if _, err := s.audit.Append(now, ev.correlationID, ev.proposalID, ev.actor, ev.typ, ev.payload); err != nil {
			s.degrade(contract.CodeAuditUnavailable, err.Error())
			return contract.E(http.StatusServiceUnavailable, contract.CodeAuditUnavailable, "the audit log could not be written; nothing further will be attempted")
		}
	}
	if len(events) == 0 {
		return nil
	}
	// Anchor the events just written, so that removing them from the end of
	// the log is detected at the next start.
	s.st.AuditSeq, s.st.AuditHead = s.audit.Head()
	if err := store.Save(s.statePath, &s.st); err != nil {
		s.degrade(contract.CodeStatePersist, err.Error())
		return contract.E(http.StatusServiceUnavailable, contract.CodeStatePersist, "state could not be saved; nothing further will be attempted")
	}
	return nil
}

// record writes an audit event for something that changed no state, such as
// a refusal. Failure to record still closes the gate.
func (s *Service) record(now time.Time, ev pendingEvent) {
	if s.degraded != "" {
		return
	}
	if _, err := s.audit.Append(now, ev.correlationID, ev.proposalID, ev.actor, ev.typ, ev.payload); err != nil {
		s.degrade(contract.CodeAuditUnavailable, err.Error())
	}
}

// safeID keeps caller-supplied identifiers out of the audit log unless they
// are well formed.
func safeID(id string) string {
	if id == "" || contract.ValidID(id) {
		return id
	}
	return "invalid"
}

// authorize enforces a scope. Every refusal is counted and audited, so an
// agent probing for write access leaves evidence.
func (s *Service) authorize(pr Principal, scope, action, correlationID, proposalID string) *contract.Error {
	if pr.Scopes[scope] {
		return nil
	}
	s.metrics.Inc("gate_auth_denied_total", "scope", scope, "kind", pr.Kind)
	s.record(s.clk.Now(), pendingEvent{safeID(correlationID), safeID(proposalID), pr.ID, "auth.denied",
		map[string]any{"scope": scope, "action": action, "principal_kind": pr.Kind}})
	return contract.E(http.StatusForbidden, contract.CodeScopeDenied,
		"this credential may not %s (requires scope %s)", action, scope)
}

func (s *Service) effectiveStatus(rec *proposalRecord, now time.Time) string {
	if (rec.Status == contract.ProposalAwaitingApproval || rec.Status == contract.ProposalApproved) &&
		!now.Before(rec.Proposal.ExpiresAt) {
		return contract.ProposalExpired
	}
	return rec.Status
}

func (s *Service) view(rec *proposalRecord, now time.Time) ProposalView {
	v := ProposalView{
		Proposal:     rec.Proposal,
		Status:       s.effectiveStatus(rec, now),
		Decisions:    append([]contract.PolicyDecision{}, rec.Decisions...),
		SupersededBy: rec.SupersededBy,
		RegisteredAt: rec.RegisteredAt,
	}
	if n := len(rec.Decisions); n > 0 {
		last := rec.Decisions[n-1]
		v.Decision = &last
	}
	if a, ok := s.st.Approvals[rec.ApprovalID]; ok {
		copied := *a
		v.Approval = &copied
	}
	if e, ok := s.st.Executions[rec.ExecutionID]; ok {
		copied := *e
		v.Execution = &copied
	}
	return v
}

// inputs gathers everything the policy function reads. The gate reads market
// and portfolio data itself; it never accepts them from the agent.
func (s *Service) inputs(stage string, p *contract.OrderProposal, ref *contract.ApprovalRef, now time.Time) contract.DecisionInputs {
	in := contract.DecisionInputs{
		Stage: stage, Now: now, GateMode: s.mode, KillSwitch: s.st.KillSwitch,
		Proposal: *p, Approval: ref, DuplicateProposalIDs: []string{},
	}
	in.Proposal.Evidence = nil // the digest stays; the body is not a policy input

	isin := p.Instrument.ISIN
	if rec, ok := s.venue.Instrument(p.Instrument.InstrumentKey); ok {
		in.Master = &contract.MasterRecord{Instrument: rec.Instrument, Tradable: rec.Tradable}
		isin = rec.ISIN
	}
	if q, err := s.venue.Quote(p.Instrument.InstrumentKey); err == nil {
		in.Quote = &q
	} else {
		in.QuoteError = err.Error()
	}
	if pf, err := s.venue.PortfolioFor(isin); err == nil {
		in.Portfolio = &pf
	} else {
		in.PortfolioError = err.Error()
	}
	in.DayNotionalPaise = s.venue.DayNotional(s.bundle.TradingDate(now))
	in.OrdersLastSecond = s.venue.OrdersSince(now.Add(-time.Second))
	in.OrdersLastMinute = s.venue.OrdersSince(now.Add(-time.Minute))

	if stage == contract.StagePreApproval {
		window := time.Duration(s.bundle.DuplicateWindowSeconds) * time.Second
		for _, id := range s.st.ProposalOrder {
			other := s.st.Proposals[id]
			o := &other.Proposal
			status := s.effectiveStatus(other, now)
			live := status == contract.ProposalAwaitingApproval || status == contract.ProposalApproved
			if id == p.ProposalID || !live || other.RegisteredAt.Before(now.Add(-window)) {
				continue
			}
			samePrice := (o.LimitPricePaise == nil && p.LimitPricePaise == nil) ||
				(o.LimitPricePaise != nil && p.LimitPricePaise != nil && *o.LimitPricePaise == *p.LimitPricePaise)
			if o.PrincipalID == p.PrincipalID && o.Instrument.InstrumentKey == p.Instrument.InstrumentKey &&
				o.Side == p.Side && o.Product == p.Product && o.OrderType == p.OrderType &&
				o.Quantity == p.Quantity && samePrice {
				in.DuplicateProposalIDs = append(in.DuplicateProposalIDs, id)
			}
		}
	}
	return in
}

func (s *Service) evaluate(stage string, p *contract.OrderProposal, ref *contract.ApprovalRef, now time.Time) contract.PolicyDecision {
	started := time.Now()
	dec := policy.Evaluate(s.bundle, s.fees, s.inputs(stage, p, ref, now))
	dec.DecisionID = s.nextID("dec")
	s.metrics.Observe("gate_policy_evaluation_seconds", time.Since(started).Seconds(), "stage", stage)
	if dec.QuoteAgeMs != nil && *dec.QuoteAgeMs >= 0 {
		s.metrics.Observe("gate_quote_age_seconds", float64(*dec.QuoteAgeMs)/1000, "stage", stage)
	}
	for _, code := range dec.Violations {
		s.metrics.Inc("gate_policy_violations_total", "code", code, "stage", stage)
	}
	return dec
}

func registeredPayload(p *contract.OrderProposal, status string) map[string]any {
	// The evidence is stored as the exact string that was hashed, so the audit
	// log alone can prove the digest. The proposal copy carries the digest only.
	stripped := *p
	stripped.Evidence = nil
	return map[string]any{"proposal": stripped, "evidence_json": string(p.Evidence), "status": status}
}

// Register validates, stores and evaluates a proposal. Invalid input is
// refused; a proposal that breaks policy is stored with a DENY so that the
// refusal is on the record.
func (s *Service) Register(pr Principal, p contract.OrderProposal) (ProposalView, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	now := s.clk.Now()
	if e := s.authorize(pr, ScopeProposalRegister, "register a proposal", p.CorrelationID, p.ProposalID); e != nil {
		return ProposalView{}, e
	}
	if e := s.writable(); e != nil {
		return ProposalView{}, e
	}
	refuse := func(e *contract.Error) (ProposalView, *contract.Error) {
		s.metrics.Inc("gate_proposals_total", "result", "INVALID")
		s.record(now, pendingEvent{safeID(p.CorrelationID), "", pr.ID, "proposal.refused",
			map[string]any{"code": e.Code, "message": e.Message, "proposal_id": safeID(p.ProposalID)}})
		return ProposalView{}, e
	}
	if e := contract.ValidateProposal(&p); e != nil {
		return refuse(e)
	}
	// Identity comes from the credential. An agent cannot name another
	// agent, another user or another account.
	if p.AgentID != pr.ID {
		return refuse(contract.E(http.StatusForbidden, contract.CodeAgentMismatch, "agent_id does not match the authenticated agent"))
	}
	if p.AccountID != pr.AccountID || p.PrincipalID != pr.UserID {
		return refuse(contract.E(http.StatusForbidden, contract.CodeAccountMismatch, "this credential does not act for that account"))
	}
	if existing, ok := s.st.Proposals[p.ProposalID]; ok {
		if existing.Proposal.TermsHash == p.TermsHash {
			return s.view(existing, now), nil // same proposal sent again: no new record
		}
		return refuse(contract.E(http.StatusConflict, contract.CodeProposalExists,
			"proposal_id is already registered with different terms; a proposal is immutable"))
	}

	var old *proposalRecord
	if p.Supersedes != nil {
		old = s.st.Proposals[*p.Supersedes]
		switch {
		case old == nil:
			return refuse(contract.E(http.StatusNotFound, contract.CodeNotFound, "the proposal named in supersedes does not exist"))
		case old.Proposal.PrincipalID != p.PrincipalID:
			return refuse(contract.E(http.StatusForbidden, contract.CodeAccountMismatch, "the superseded proposal belongs to another account"))
		case old.Status == contract.ProposalSubmitted:
			return refuse(contract.E(http.StatusConflict, contract.CodeProposalSubmitted, "the superseded proposal was already submitted"))
		case old.Status == contract.ProposalSuperseded:
			return refuse(contract.E(http.StatusConflict, contract.CodeProposalSuperseded, "the superseded proposal was already replaced"))
		}
	}

	var events []pendingEvent
	if old != nil {
		// Replace first, so the old proposal is not reported as a duplicate.
		old.Status, old.SupersededBy = contract.ProposalSuperseded, p.ProposalID
		if a, ok := s.st.Approvals[old.ApprovalID]; ok && a.Status == contract.ApprovalIssued {
			a.Status = contract.ApprovalRevoked
			events = append(events, pendingEvent{old.Proposal.CorrelationID, old.Proposal.ProposalID, "gate", "approval.revoked",
				map[string]any{"approval_id": a.ApprovalID, "reason": "proposal superseded by " + p.ProposalID}})
		}
		events = append(events, pendingEvent{old.Proposal.CorrelationID, old.Proposal.ProposalID, pr.ID, "proposal.superseded",
			map[string]any{"superseded_by": p.ProposalID}})
	}

	dec := s.evaluate(contract.StagePreApproval, &p, nil, now)
	status := contract.ProposalAwaitingApproval
	if dec.Result != contract.ResultAllow {
		status = contract.ProposalPolicyDenied
	}
	rec := &proposalRecord{Proposal: p, Status: status, Decisions: []contract.PolicyDecision{dec}, RegisteredAt: now}
	s.st.Proposals[p.ProposalID] = rec
	s.st.ProposalOrder = append(s.st.ProposalOrder, p.ProposalID)

	events = append(events,
		pendingEvent{p.CorrelationID, p.ProposalID, pr.ID, "proposal.registered", registeredPayload(&p, status)},
		pendingEvent{p.CorrelationID, p.ProposalID, "gate", "policy.evaluated", map[string]any{"decision": dec}},
	)
	if e := s.commit(now, events...); e != nil {
		return ProposalView{}, e
	}
	s.metrics.Inc("gate_proposals_total", "result", dec.Result)
	return s.view(rec, now), nil
}

// Proposal returns one proposal.
func (s *Service) Proposal(pr Principal, id string) (ProposalView, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.authorize(pr, ScopeProposalRead, "read proposals", "", id); e != nil {
		return ProposalView{}, e
	}
	rec, ok := s.st.Proposals[id]
	if !ok {
		return ProposalView{}, contract.E(http.StatusNotFound, contract.CodeNotFound, "no such proposal")
	}
	return s.view(rec, s.clk.Now()), nil
}

// Proposals lists proposals, newest first.
func (s *Service) Proposals(pr Principal) ([]ProposalView, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.authorize(pr, ScopeProposalRead, "read proposals", "", ""); e != nil {
		return nil, e
	}
	now := s.clk.Now()
	out := []ProposalView{}
	for i := len(s.st.ProposalOrder) - 1; i >= 0; i-- {
		out = append(out, s.view(s.st.Proposals[s.st.ProposalOrder[i]], now))
	}
	return out, nil
}

// Decide records the account owner's approval or rejection. The caller must
// present the terms hash they reviewed; it is compared with a hash recomputed
// from the stored terms, not with the stored hash.
func (s *Service) Decide(pr Principal, req DecideRequest) (DecideResponse, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	now := s.clk.Now()
	rec := s.st.Proposals[req.ProposalID]
	correlationID := ""
	if rec != nil {
		correlationID = rec.Proposal.CorrelationID
	}
	if e := s.authorize(pr, ScopeApprovalGrant, "approve or reject a proposal", correlationID, req.ProposalID); e != nil {
		return DecideResponse{}, e
	}
	if e := s.writable(); e != nil {
		return DecideResponse{}, e
	}
	if req.Decision != contract.DecisionApprove && req.Decision != contract.DecisionReject {
		return DecideResponse{}, contract.E(http.StatusUnprocessableEntity, contract.CodeInvalidField, "decision must be APPROVE or REJECT").With("field", "decision")
	}
	if rec == nil {
		return DecideResponse{}, contract.E(http.StatusNotFound, contract.CodeNotFound, "no such proposal")
	}
	refuse := func(e *contract.Error) (DecideResponse, *contract.Error) {
		s.metrics.Inc("gate_approvals_total", "decision", "REFUSED")
		s.record(now, pendingEvent{correlationID, req.ProposalID, pr.ID, "approval.refused",
			map[string]any{"code": e.Code, "message": e.Message, "requested": req.Decision}})
		return DecideResponse{}, e
	}
	p := &rec.Proposal
	if pr.UserID != p.PrincipalID || pr.AccountID != p.AccountID {
		return refuse(contract.E(http.StatusForbidden, contract.CodeApproverMismatch, "only the account owner can decide this proposal"))
	}
	switch s.effectiveStatus(rec, now) {
	case contract.ProposalSuperseded:
		return refuse(contract.E(http.StatusConflict, contract.CodeProposalSuperseded, "this proposal was replaced by %s", rec.SupersededBy))
	case contract.ProposalExpired:
		return refuse(contract.E(http.StatusConflict, contract.CodeProposalExpired, "this proposal has expired"))
	case contract.ProposalApproved, contract.ProposalRejected, contract.ProposalSubmitted:
		return refuse(contract.E(http.StatusConflict, contract.CodeAlreadyDecided, "this proposal has already been decided").With("approval_id", rec.ApprovalID))
	}
	if live := contract.ComputeTermsHash(p); req.TermsHash != live || p.TermsHash != live {
		return refuse(contract.E(http.StatusConflict, contract.CodeTermsHashMismatch,
			"the terms you reviewed are not the terms on file; fetch the proposal again and review it"))
	}
	if req.Decision == contract.DecisionApprove && rec.Status != contract.ProposalAwaitingApproval {
		return refuse(contract.E(http.StatusConflict, contract.CodePolicyNotPassed,
			"this proposal did not pass the policy checks and cannot be approved"))
	}

	ttl := time.Duration(s.bundle.Freshness.ApprovalTTLSeconds) * time.Second
	a, token, err := s.approvals.Issue(p, s.nextID("apr"), pr.UserID, req.Decision, now, ttl)
	if err != nil {
		return DecideResponse{}, contract.E(http.StatusInternalServerError, contract.CodeInternal, "could not issue the approval")
	}
	s.st.Approvals[a.ApprovalID] = &a
	rec.ApprovalID = a.ApprovalID
	eventType := "approval.granted"
	rec.Status = contract.ProposalApproved
	if req.Decision == contract.DecisionReject {
		eventType, rec.Status = "approval.rejected", contract.ProposalRejected
	}
	if e := s.commit(now, pendingEvent{correlationID, req.ProposalID, pr.ID, eventType, map[string]any{"approval": a}}); e != nil {
		return DecideResponse{}, e
	}
	s.metrics.Inc("gate_approvals_total", "decision", req.Decision)
	resp := DecideResponse{Approval: a, Proposal: s.view(rec, now)}
	if token != "" {
		resp.ApprovalToken = &token
	}
	return resp, nil
}

func applyOrder(exec *contract.PaperExecution, o venue.Order) {
	venueID := o.VenueOrderID
	exec.VenueOrderID = &venueID
	exec.Status = o.Status
	exec.FilledQuantity = o.FilledQuantity
	exec.AvgFillPricePaise = o.AvgFillPricePaise
	exec.ChargesPaise = o.ChargesPaise
	exec.Fills = append([]contract.Fill{}, o.Fills...)
	exec.RejectReason = o.RejectReason
	exec.Outcome = contract.OutcomeAcked
	if o.Status == contract.StatusRejected {
		exec.Outcome = contract.OutcomeRejected
	}
	exec.UpdatedAt = o.UpdatedAt
}

// Execute redeems an approval for exactly one paper order.
//
// The order of operations is the safety argument:
//  1. verify the token, its binding to this proposal and the unchanged terms;
//  2. re-run the full policy on data read now, not on what was true at approval;
//  3. consume the approval and save that fact before anything is sent;
//  4. send one order, keyed by an ID derived from the approval.
//
// A failure before step 3 leaves the approval usable. A failure after it
// leaves the approval spent, so no retry can produce a second order.
func (s *Service) Execute(pr Principal, req ExecuteRequest) (contract.PaperExecution, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	now := s.clk.Now()
	rec := s.st.Proposals[req.ProposalID]
	correlationID := ""
	if rec != nil {
		correlationID = rec.Proposal.CorrelationID
	}
	if e := s.authorize(pr, ScopeExecutionSubmit, "submit an order", correlationID, req.ProposalID); e != nil {
		return contract.PaperExecution{}, e
	}
	if e := s.writable(); e != nil {
		return contract.PaperExecution{}, e
	}
	if rec == nil {
		return contract.PaperExecution{}, contract.E(http.StatusNotFound, contract.CodeNotFound, "no such proposal")
	}
	refuse := func(e *contract.Error) (contract.PaperExecution, *contract.Error) {
		s.metrics.Inc("gate_execution_denials_total", "code", e.Code)
		s.record(now, pendingEvent{correlationID, req.ProposalID, pr.ID, "execution.refused",
			map[string]any{"code": e.Code, "message": e.Message}})
		return contract.PaperExecution{}, e
	}
	p := &rec.Proposal

	// 1. Authorisation.
	var a *contract.Approval
	if approvalID, _, ok := approval.ParseToken(req.ApprovalToken); ok {
		a = s.st.Approvals[approvalID]
	}
	if e := s.approvals.Verify(req.ApprovalToken, a, p, now); e != nil {
		if e.Code == contract.CodeApprovalConsumed {
			s.metrics.Inc("gate_approval_replays_blocked_total")
			if a.ExecutionID != nil {
				e = e.With("execution_id", *a.ExecutionID)
			}
		}
		return refuse(e)
	}
	if req.TermsHash != a.TermsHash {
		return refuse(contract.E(http.StatusConflict, contract.CodeTermsChanged,
			"the terms you asked to execute are not the terms that were approved"))
	}
	if pr.UserID != p.PrincipalID || pr.AccountID != p.AccountID {
		return refuse(contract.E(http.StatusForbidden, contract.CodeApproverMismatch, "only the account owner can submit this order"))
	}
	switch rec.Status {
	case contract.ProposalApproved:
	case contract.ProposalSuperseded:
		return refuse(contract.E(http.StatusConflict, contract.CodeProposalSuperseded, "this proposal was replaced by %s", rec.SupersededBy))
	default:
		return refuse(contract.E(http.StatusConflict, contract.CodeApprovalNotGranted, "this proposal is %s and cannot be submitted", rec.Status))
	}

	// 2. Deterministic checks on fresh data.
	dec := s.evaluate(contract.StagePreExecution, p, &contract.ApprovalRef{ApprovalID: a.ApprovalID, ApproverID: a.ApproverID}, now)
	rec.Decisions = append(rec.Decisions, dec)
	evaluated := pendingEvent{correlationID, p.ProposalID, "gate", "policy.evaluated", map[string]any{"decision": dec}}
	if dec.Result != contract.ResultAllow {
		e := contract.E(http.StatusConflict, contract.CodePolicyDenied, "the order no longer passes the policy checks").
			With("violations", dec.Violations).With("decision_id", dec.DecisionID)
		s.metrics.Inc("gate_execution_denials_total", "code", e.Code)
		// The approval is not consumed: nothing was sent, and it stays bound to
		// the same terms until it expires.
		if ce := s.commit(now, evaluated, pendingEvent{correlationID, p.ProposalID, pr.ID, "execution.refused",
			map[string]any{"code": e.Code, "violations": dec.Violations, "decision_id": dec.DecisionID}}); ce != nil {
			return contract.PaperExecution{}, ce
		}
		return contract.PaperExecution{}, e
	}

	// 3. Consume the approval durably before sending anything.
	execID := s.nextID("exe")
	clientOrderID := "ATP-" + a.ApprovalID
	permit, e := s.approvals.Redeem(req.ApprovalToken, a, p, now, execID, clientOrderID)
	if e != nil {
		return refuse(e)
	}
	exec := &contract.PaperExecution{
		SchemaVersion: contract.SchemaVersion, ExecutionID: execID, ProposalID: p.ProposalID, ApprovalID: a.ApprovalID,
		TermsHash: a.TermsHash, CorrelationID: correlationID, DecisionID: dec.DecisionID,
		Mode: s.mode, Environment: contract.EnvironmentPaper, ClientOrderID: clientOrderID,
		Outcome: contract.OutcomeUnknown, Status: contract.StatusSubmitting,
		InstrumentKey: p.Instrument.InstrumentKey, Side: p.Side, Product: p.Product, OrderType: p.OrderType,
		Quantity: p.Quantity, LimitPricePaise: p.LimitPricePaise, Fills: []contract.Fill{},
		SubmittedAt: now, UpdatedAt: now,
	}
	s.st.Executions[execID] = exec
	rec.ExecutionID, rec.Status = execID, contract.ProposalSubmitted
	if ce := s.commit(now, evaluated,
		pendingEvent{correlationID, p.ProposalID, "gate", "approval.consumed",
			map[string]any{"approval_id": a.ApprovalID, "execution_id": execID, "client_order_id": clientOrderID}},
	); ce != nil {
		return contract.PaperExecution{}, ce
	}
	if s.beforeDispatch != nil {
		if err := s.beforeDispatch(); err != nil {
			return contract.PaperExecution{}, contract.E(http.StatusInternalServerError, contract.CodeInternal, "%s", err.Error())
		}
	}

	// 4. The only order write in the system. It is never retried.
	order, err := s.venue.PlaceOrder(permit, venue.OrderRequest{
		ClientOrderID: clientOrderID, TermsHash: a.TermsHash, InstrumentKey: p.Instrument.InstrumentKey,
		Side: p.Side, Product: p.Product, OrderType: p.OrderType, Quantity: p.Quantity, LimitPricePaise: p.LimitPricePaise,
	})
	eventType := "execution.acknowledged"
	switch {
	case err == nil:
		applyOrder(exec, order)
		if exec.Outcome == contract.OutcomeRejected {
			eventType = "execution.rejected"
		}
	case errors.Is(err, venue.ErrAmbiguous):
		// The write may have landed. Only a status read can settle it.
		exec.Outcome, exec.Status, exec.RejectReason = contract.OutcomeUnknown, contract.StatusUnknown, err.Error()
		eventType = "execution.outcome_unknown"
	default:
		exec.Outcome, exec.Status, exec.RejectReason = contract.OutcomeNotPlaced, contract.StatusNotPlaced, err.Error()
		eventType = "execution.not_placed"
	}
	s.metrics.Inc("gate_executions_total", "outcome", exec.Outcome)
	if ce := s.commit(now, pendingEvent{correlationID, p.ProposalID, "gate", eventType, map[string]any{"execution": exec}}); ce != nil {
		return *exec, ce
	}
	return *exec, nil
}

func terminal(status string) bool {
	return status == contract.StatusComplete || status == contract.StatusRejected || status == contract.StatusNotPlaced
}

// Execution returns an execution after refreshing it from the venue. A read
// is safe to retry, so it is retried a bounded number of times. An UNKNOWN
// outcome is settled here and only here: by asking the venue whether it holds
// the order, never by sending the order again.
func (s *Service) Execution(pr Principal, id string) (contract.PaperExecution, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.authorize(pr, ScopeProposalRead, "read executions", "", ""); e != nil {
		return contract.PaperExecution{}, e
	}
	exec, ok := s.st.Executions[id]
	if !ok {
		return contract.PaperExecution{}, contract.E(http.StatusNotFound, contract.CodeNotFound, "no such execution")
	}
	if terminal(exec.Status) || s.degraded != "" {
		return *exec, nil
	}
	var (
		order venue.Order
		found bool
		err   error
	)
	for attempt := 0; attempt < 3; attempt++ {
		if order, found, err = s.venue.OrderByClientID(exec.ClientOrderID); err == nil {
			break
		}
	}
	if err != nil {
		s.metrics.Inc("gate_reconciliations_total", "result", "status_unavailable")
		return *exec, nil // still unknown; say so rather than guess
	}
	now := s.clk.Now()
	unresolved := exec.Outcome == contract.OutcomeUnknown
	before, _ := json.Marshal(exec)
	var events []pendingEvent
	if !found {
		if !unresolved {
			return *exec, nil
		}
		exec.Outcome, exec.Status, exec.UpdatedAt = contract.OutcomeNotPlaced, contract.StatusNotPlaced, now
		exec.RejectReason = "the venue confirmed it holds no order with this client_order_id"
		s.metrics.Inc("gate_reconciliations_total", "result", "not_placed")
		events = append(events, pendingEvent{exec.CorrelationID, exec.ProposalID, "gate", "execution.reconciled",
			map[string]any{"result": "NOT_PLACED", "execution": exec}})
	} else {
		applyOrder(exec, order)
		if unresolved {
			s.metrics.Inc("gate_reconciliations_total", "result", "found")
			events = append(events, pendingEvent{exec.CorrelationID, exec.ProposalID, "gate", "execution.reconciled",
				map[string]any{"result": "FOUND", "execution": exec}})
		}
	}
	after, _ := json.Marshal(exec)
	if string(before) == string(after) {
		return *exec, nil
	}
	if len(events) == 0 {
		events = append(events, pendingEvent{exec.CorrelationID, exec.ProposalID, "gate", "execution.updated",
			map[string]any{"execution": exec}})
	}
	if e := s.commit(now, events...); e != nil {
		return *exec, e
	}
	return *exec, nil
}

// AppendAgentEvent lets the agent add its own steps to the same chain. The
// type is confined to the agent.* namespace, so the agent can describe what
// it did but cannot write an event that reads as a gate decision.
func (s *Service) AppendAgentEvent(pr Principal, ev AgentEvent) (audit.Event, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.authorize(pr, ScopeAuditAppend, "append audit events", ev.CorrelationID, ev.ProposalID); e != nil {
		return audit.Event{}, e
	}
	if e := s.writable(); e != nil {
		return audit.Event{}, e
	}
	switch {
	case !agentEventType.MatchString(ev.Type):
		return audit.Event{}, contract.E(http.StatusUnprocessableEntity, contract.CodeEventTypeNotAllowed, "event type must be in the agent.* namespace")
	case !contract.ValidID(ev.CorrelationID):
		return audit.Event{}, contract.E(http.StatusUnprocessableEntity, contract.CodeInvalidField, "correlation_id is required").With("field", "correlation_id")
	case ev.ProposalID != "" && !contract.ValidID(ev.ProposalID):
		return audit.Event{}, contract.E(http.StatusUnprocessableEntity, contract.CodeInvalidField, "proposal_id is malformed").With("field", "proposal_id")
	case len(ev.Payload) > maxAgentPayload:
		return audit.Event{}, contract.E(http.StatusRequestEntityTooLarge, contract.CodePayloadTooLarge, "audit payload is too large")
	}
	var payload any = map[string]any{}
	if len(ev.Payload) > 0 {
		if err := json.Unmarshal(ev.Payload, &payload); err != nil {
			return audit.Event{}, contract.E(http.StatusUnprocessableEntity, contract.CodeInvalidRequest, "payload is not valid JSON")
		}
		payload = ev.Payload
	}
	recorded, err := s.audit.Append(s.clk.Now(), ev.CorrelationID, ev.ProposalID, pr.ID, ev.Type, payload)
	if err != nil {
		s.degrade(contract.CodeAuditUnavailable, err.Error())
		return audit.Event{}, contract.E(http.StatusServiceUnavailable, contract.CodeAuditUnavailable, "the audit log could not be written")
	}
	return recorded, nil
}

// AuditEvents returns events for a correlation ID or a proposal.
func (s *Service) AuditEvents(pr Principal, f audit.Filter) ([]audit.Event, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.authorize(pr, ScopeAuditRead, "read the audit log", f.CorrelationID, f.ProposalID); e != nil {
		return nil, e
	}
	if f.CorrelationID == "" && f.ProposalID == "" {
		return nil, contract.E(http.StatusUnprocessableEntity, contract.CodeInvalidRequest, "give a correlation_id or a proposal_id")
	}
	return s.audit.Query(f), nil
}

// AuditVerify re-reads the log from disk and verifies the whole chain.
func (s *Service) AuditVerify(pr Principal) (audit.VerifyResult, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.authorize(pr, ScopeAuditRead, "verify the audit log", "", ""); e != nil {
		return audit.VerifyResult{}, e
	}
	res := s.audit.Verify()
	if !res.OK && s.degraded == "" {
		s.degrade(contract.CodeAuditChainBroken, res.Reason)
	}
	return res, nil
}

// SetKillSwitch stops or resumes all order flow. Turning it on is always
// allowed, even when the gate is degraded.
func (s *Service) SetKillSwitch(pr Principal, active bool) (Health, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.authorize(pr, ScopeKillSwitch, "set the kill switch", "", ""); e != nil {
		return Health{}, e
	}
	if !active {
		if e := s.writable(); e != nil {
			return Health{}, e
		}
	}
	s.st.KillSwitch = active
	if s.degraded == "" {
		if e := s.commit(s.clk.Now(), pendingEvent{"system", "", pr.ID, "killswitch.changed", map[string]any{"active": active}}); e != nil {
			return Health{}, e
		}
	}
	return s.health(), nil
}

// --- fixture administration -------------------------------------------------

func (s *Service) fixtureAdmin(pr Principal, action string) *contract.Error {
	if e := s.authorize(pr, ScopeFixtureAdmin, action, "", ""); e != nil {
		return e
	}
	if s.mode != contract.ModeFixture || s.fixture == nil {
		return contract.E(http.StatusNotFound, contract.CodeNotFound, "fixture controls exist only in fixture mode")
	}
	return s.writable()
}

// AdvanceClock moves the fixture clock forward.
func (s *Service) AdvanceClock(pr Principal, seconds int64) (Health, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.fixtureAdmin(pr, "advance the fixture clock"); e != nil {
		return Health{}, e
	}
	if seconds <= 0 || seconds > 7*24*3600 {
		return Health{}, contract.E(http.StatusUnprocessableEntity, contract.CodeInvalidFixtureChange, "seconds must be between 1 and 604800")
	}
	s.fixture.Advance(time.Duration(seconds) * time.Second)
	if e := s.commit(s.clk.Now(), pendingEvent{"system", "", pr.ID, "fixture.clock_advanced", map[string]any{"seconds": seconds}}); e != nil {
		return Health{}, e
	}
	return s.health(), nil
}

// SetFaults replaces the venue's injected faults.
func (s *Service) SetFaults(pr Principal, f venue.Faults) (Health, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.fixtureAdmin(pr, "inject faults"); e != nil {
		return Health{}, e
	}
	if err := s.venue.SetFaults(f); err != nil {
		return Health{}, contract.E(http.StatusUnprocessableEntity, contract.CodeInvalidFixtureChange, "%s", err.Error())
	}
	if e := s.commit(s.clk.Now(), pendingEvent{"system", "", pr.ID, "fixture.faults_set", map[string]any{"faults": f}}); e != nil {
		return Health{}, e
	}
	return s.health(), nil
}

// Reset returns the fixture world to its starting point. The audit log is
// append-only and is not cleared: the reset is itself recorded.
func (s *Service) Reset(pr Principal) (Health, *contract.Error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if e := s.fixtureAdmin(pr, "reset the fixture world"); e != nil {
		return Health{}, e
	}
	if err := s.venue.Reset(); err != nil {
		return Health{}, contract.E(http.StatusInternalServerError, contract.CodeInternal, "%s", err.Error())
	}
	counters := s.st.Counters // IDs stay unique across a reset
	s.st = newState()
	s.st.Counters = counters
	s.fixture.SetOffset(0)
	if e := s.commit(s.clk.Now(), pendingEvent{"system", "", pr.ID, "fixture.reset", map[string]any{}}); e != nil {
		return Health{}, e
	}
	return s.health(), nil
}

// --- read-only tools -----------------------------------------------------------

func (s *Service) envelope(scope, source string, partial bool, data any) contract.BrokerResult {
	return contract.BrokerResult{
		SchemaVersion: contract.SchemaVersion, AsOf: s.clk.Now(), Scope: scope, Partial: partial, Source: source, Data: data,
	}
}

func sourceError(err error) *contract.Error {
	if errors.Is(err, venue.ErrNotFound) {
		return contract.E(http.StatusNotFound, contract.CodeNotFound, "%s", err.Error())
	}
	return contract.E(http.StatusServiceUnavailable, contract.CodeSourceUnavail, "%s", err.Error())
}

// SearchInstruments is the read-only instrument lookup tool.
func (s *Service) SearchInstruments(pr Principal, query, exchange string) (contract.BrokerResult, *contract.Error) {
	if e := s.readScope(pr, ScopeMarketRead, "read market data"); e != nil {
		return contract.BrokerResult{}, e
	}
	return s.envelope(ScopeMarketRead, "fixture:synthetic-instruments", false, s.venue.Search(query, exchange)), nil
}

// Quote is the read-only quote tool.
func (s *Service) Quote(pr Principal, key string) (contract.BrokerResult, *contract.Error) {
	if e := s.readScope(pr, ScopeMarketRead, "read market data"); e != nil {
		return contract.BrokerResult{}, e
	}
	q, err := s.venue.Quote(key)
	if err != nil {
		return contract.BrokerResult{}, sourceError(err)
	}
	return s.envelope(ScopeMarketRead, q.Source, false, q), nil
}

// Funds is the read-only funds tool.
func (s *Service) Funds(pr Principal) (contract.BrokerResult, *contract.Error) {
	if e := s.readScope(pr, ScopePortfolioRead, "read the portfolio"); e != nil {
		return contract.BrokerResult{}, e
	}
	f, err := s.venue.Funds()
	if err != nil {
		return contract.BrokerResult{}, sourceError(err)
	}
	return s.envelope(ScopePortfolioRead, s.venue.PortfolioSource(), false, f), nil
}

// Holdings is the read-only holdings tool.
func (s *Service) Holdings(pr Principal) (contract.BrokerResult, *contract.Error) {
	if e := s.readScope(pr, ScopePortfolioRead, "read the portfolio"); e != nil {
		return contract.BrokerResult{}, e
	}
	h, err := s.venue.Holdings()
	if err != nil {
		return contract.BrokerResult{}, sourceError(err)
	}
	return s.envelope(ScopePortfolioRead, s.venue.PortfolioSource(), false, h), nil
}

// Positions is the read-only day-positions tool.
func (s *Service) Positions(pr Principal) (contract.BrokerResult, *contract.Error) {
	if e := s.readScope(pr, ScopePortfolioRead, "read the portfolio"); e != nil {
		return contract.BrokerResult{}, e
	}
	p, err := s.venue.Positions()
	if err != nil {
		return contract.BrokerResult{}, sourceError(err)
	}
	return s.envelope(ScopePortfolioRead, s.venue.PortfolioSource(), false, p), nil
}

// Orders is the read-only order-book tool.
func (s *Service) Orders(pr Principal) (contract.BrokerResult, *contract.Error) {
	if e := s.readScope(pr, ScopePortfolioRead, "read the portfolio"); e != nil {
		return contract.BrokerResult{}, e
	}
	o, err := s.venue.Orders()
	if err != nil {
		return contract.BrokerResult{}, sourceError(err)
	}
	return s.envelope(ScopePortfolioRead, s.venue.PortfolioSource(), false, o), nil
}

func (s *Service) readScope(pr Principal, scope, action string) *contract.Error {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.authorize(pr, scope, action, "", "")
}

// --- status ------------------------------------------------------------------------

// Health reports operational status. It needs no scope.
func (s *Service) Health() Health {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.health()
}

func (s *Service) health() Health {
	// Health does not re-read the log: Audit.OK says no break has been detected
	// (at startup, on a write, or by an explicit verify), and HeadHash is the
	// hash of the newest event.
	_, head := s.audit.Head()
	h := Health{
		Status: "ok", Mode: s.mode, Environment: contract.EnvironmentPaper, Now: s.clk.Now(), ClockKind: "system",
		KillSwitch: s.st.KillSwitch, PolicyID: s.bundle.PolicyID, PolicyVersion: s.bundle.Version, PolicyHash: s.bundle.Hash,
		FeeSchedule: s.fees.ScheduleID + " " + s.fees.Version,
		Audit:       audit.VerifyResult{OK: s.degraded != contract.CodeAuditChainBroken, Events: s.audit.Len(), HeadHash: head},
		Proposals:   len(s.st.Proposals), Approvals: len(s.st.Approvals), Executions: len(s.st.Executions),
		Faults: s.venue.Faults(),
	}
	if s.fixture != nil {
		h.ClockKind = "fixture-frozen"
		if s.fixture.Ticking() {
			h.ClockKind = "fixture-ticking"
		}
	}
	if s.degraded != "" {
		h.Status, h.DegradedReason = "degraded", s.degraded+": "+s.degradedReason
	}
	return h
}

// Policy returns the active policy bundle and fee schedule.
func (s *Service) Policy() map[string]any {
	return map[string]any{
		"policy": s.bundle, "policy_hash": s.bundle.Hash,
		"fee_schedule": s.fees, "fee_schedule_hash": s.fees.Hash,
	}
}

// Now is the gate's clock, exposed so that the agent stamps proposals with
// the same time source the gate judges them by.
func (s *Service) Now() time.Time { return s.clk.Now() }

// Mode is the execution mode.
func (s *Service) Mode() string { return s.mode }

// Account identifies the single paper account and its owner.
func (s *Service) Account() (accountID, principalID string) {
	return s.venue.AccountID(), s.venue.PrincipalID()
}
