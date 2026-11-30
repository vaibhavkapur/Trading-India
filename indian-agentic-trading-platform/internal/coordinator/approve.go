package coordinator

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/adapter"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

// idempotent wraps a mutating operation with scoped idempotency.
//
// The key is locked for the duration of f, so two concurrent requests with the
// same key cannot both run. A repeat with the same payload returns the stored
// response; the same key with a different payload is a conflict and runs
// nothing. f's result is stored whether it succeeded or failed with an
// APIError, so a replay of a denied request is also denied identically.
func (s *Service) idempotent(ctx context.Context, workspace, scope, key string, payload any, f func() (any, error)) (json.RawMessage, int, error) {
	if len(key) < 8 || len(key) > 128 {
		return nil, 0, apiErr(400, "INVALID_INPUT", "an Idempotency-Key of 8 to 128 characters is required")
	}
	hash, err := canon.HashValue(payload)
	if err != nil {
		return nil, 0, apiErr(400, "INVALID_INPUT", "payload is not canonical JSON: %v", err)
	}
	select {
	case s.idem <- struct{}{}:
		defer func() { <-s.idem }()
	case <-ctx.Done():
		return nil, 0, ctx.Err()
	}
	conn, err := s.DB.Acquire(ctx)
	if err != nil {
		return nil, 0, err
	}
	defer conn.Release()
	lockKey := workspace + "/" + scope + "/" + key
	if _, err := conn.Exec(ctx, "SELECT pg_advisory_lock(hashtextextended($1, 0))", lockKey); err != nil {
		return nil, 0, err
	}
	defer conn.Exec(context.WithoutCancel(ctx), "SELECT pg_advisory_unlock(hashtextextended($1, 0))", lockKey)

	var storedHash string
	var resp []byte
	var status int
	err = conn.QueryRow(ctx, "SELECT payload_hash, response, status_code FROM workflow.idempotency WHERE workspace_id=$1 AND scope=$2 AND idempotency_key=$3",
		workspace, scope, key).Scan(&storedHash, &resp, &status)
	switch {
	case err == nil && storedHash != hash:
		return nil, 0, apiErr(409, "IDEMPOTENCY_CONFLICT", "this Idempotency-Key was already used with a different payload")
	case err == nil:
		return resp, status, nil
	case !errors.Is(err, pgx.ErrNoRows):
		return nil, 0, err
	}
	result, ferr := f()
	status = 200
	if sc, ok := result.(interface{ HTTPStatus() int }); ok && ferr == nil {
		status = sc.HTTPStatus()
	}
	var body any = result
	var ae *APIError
	if errors.As(ferr, &ae) {
		status, body = ae.Status, map[string]any{"error": ae}
	} else if ferr != nil {
		return nil, 0, ferr // infrastructure failure: not recorded, safe to retry with the same key
	}
	raw, err := json.Marshal(body)
	if err != nil {
		return nil, 0, err
	}
	if _, err := conn.Exec(ctx, `INSERT INTO workflow.idempotency (workspace_id, scope, idempotency_key, payload_hash, response, status_code)
		VALUES ($1,$2,$3,$4,$5,$6)`, workspace, scope, key, hash, raw, status); err != nil {
		return nil, 0, err
	}
	return raw, status, nil
}

// Approval is a stored approval receipt.
type Approval struct {
	ApprovalID string          `json:"approval_id"`
	ProposalID string          `json:"proposal_id"`
	TermsHash  string          `json:"terms_hash"`
	Receipt    json.RawMessage `json:"receipt"`
	ExpiresAt  time.Time       `json:"expires_at"`
	ConsumedAt *time.Time      `json:"consumed_at"`
}

// Approve records the owner's approval of the exact terms identified by
// termsHash. It is the only way a proposal becomes dispatchable, and it is
// reachable only through the authenticated BFF: the planner has no tool that
// calls it.
func (s *Service) Approve(ctx context.Context, p Principal, proposalID, termsHash, idemKey string) (json.RawMessage, int, error) {
	payload := map[string]any{"proposal_id": proposalID, "terms_hash": termsHash, "approver_id": p.UserID}
	return s.idempotent(ctx, p.WorkspaceID, "approve", idemKey, payload, func() (any, error) {
		return s.approve(ctx, p, proposalID, termsHash)
	})
}

func (s *Service) approve(ctx context.Context, p Principal, proposalID, termsHash string) (*Approval, error) {
	plat, err := s.platform(ctx, s.DB)
	if err != nil {
		return nil, err
	}
	now := plat.VirtualNow
	var out *Approval
	var denied *APIError
	err = s.inTx(ctx, func(tx pgx.Tx) error {
		pr, err := s.loadProposal(ctx, tx, p.WorkspaceID, proposalID, now, true)
		if err != nil {
			return err
		}
		deny := func(status int, code, msg string) error {
			denied = &APIError{Status: status, Code: code, Message: msg}
			return s.audit(ctx, tx, p.WorkspaceID, pr.CorrelationID, p.UserID, "proposal.approve", "denied", now,
				map[string]any{"proposal_id": proposalID, "code": code})
		}
		switch {
		case pr.OwnerID != p.UserID || !p.Has("owner"):
			return deny(403, "NOT_OWNER", "only the account owner who requested the proposal can approve it")
		case pr.Status == "EXPIRED":
			return deny(409, "PROPOSAL_EXPIRED", "the proposal has expired; request a fresh preview")
		case pr.Status == "APPROVED" || pr.Status == "CONSUMED":
			return deny(409, "ALREADY_APPROVED", "the proposal has already been approved")
		case pr.Status != "AWAITING_APPROVAL" || pr.TermsHash == nil:
			return deny(422, "NOT_APPROVABLE", "the proposal was rejected and has no approvable terms")
		case termsHash != *pr.TermsHash:
			return deny(409, "TERMS_MISMATCH", "the approved terms hash does not match this proposal; nothing was approved")
		case plat.KillSwitch:
			return deny(403, "KILL_SWITCH_ACTIVE", "the kill switch is active; approvals are suspended")
		}
		var terms Terms
		var doc struct {
			Terms Terms `json:"terms"`
		}
		if err := json.Unmarshal(pr.Doc, &doc); err != nil {
			return err
		}
		terms = doc.Terms
		// The stored terms must still hash to the stored hash: the approval binds to content, not to a row id.
		if h, err := canon.HashValue(terms); err != nil || h != *pr.TermsHash {
			return deny(409, "TERMS_MISMATCH", "stored terms no longer match their hash")
		}
		if terms.PolicyRevision != plat.PolicyRevision || terms.FeeScheduleRevision != plat.FeeRevision {
			return deny(409, "POLICY_CHANGED", "policy or fee schedule changed after the preview; request a fresh preview")
		}
		g, why, err := s.activeGrant(ctx, tx, pr.AccountRef, p.WorkspaceID, "orders.paper", now)
		if err != nil {
			return err
		}
		if why != "" {
			return deny(403, "GRANT_INVALID", why)
		}
		// Approval authority: the agentic-trading-platform Go gate records the approval of the registered native proposal.
		var gate struct {
			NativeProposalID string `json:"native_proposal_id"`
			NativeTermsHash  string `json:"native_terms_hash"`
		}
		if err := json.Unmarshal(pr.NativeGate, &gate); err != nil || gate.NativeProposalID == "" {
			return deny(409, "GATE_BINDING_MISSING", "the proposal is not registered with the approval gate")
		}
		var native map[string]any
		gateEv, err := s.Ad.Call(ctx, cAgent, "gate_approve", map[string]any{"native_proposal_id": gate.NativeProposalID,
			"native_terms_hash": gate.NativeTermsHash, "approver_id": p.UserID, "decision": "approve", "as_of": utc(now), "account_ref": pr.AccountRef}, &native)
		if err != nil {
			if adapter.IsUncertain(err) {
				return apiErr(503, "APPROVAL_GATE_UNAVAILABLE", "%v", err)
			}
			return deny(409, "GATE_DENIED", "the approval gate refused the approval: "+err.Error())
		}
		native["evidence"] = evidenceRef(gateEv)

		approvalID := newID("apr")
		expires := pr.ExpiresAt.UTC()
		receipt := map[string]any{"schema_version": contracts.ApprovalReceipt, "approval_id": approvalID, "proposal_id": proposalID,
			"terms_hash": termsHash, "approver_id": p.UserID, "workspace_id": p.WorkspaceID, "mode": string(s.Mode), "grant_id": g.ID,
			"grant_version": g.Version, "policy_revision": terms.PolicyRevision, "approved_at": utc(now), "expires_at": utc(expires),
			"nonce": randHex(16), "key_id": s.Cfg.ApprovalKeyID}
		sig, err := s.sign(receipt)
		if err != nil {
			return err
		}
		receipt["signature"] = sig
		if err := contracts.ValidateValue(contracts.ApprovalReceipt, receipt); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, `INSERT INTO workflow.approvals (approval_id, proposal_id, terms_hash, approver_id, workspace_id, nonce, doc, native_gate, approved_at, expires_at)
			VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)`, approvalID, proposalID, termsHash, p.UserID, p.WorkspaceID, receipt["nonce"], receipt, native, now, expires); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, "UPDATE workflow.proposals SET status='APPROVED', doc = jsonb_set(doc, '{status}', '\"APPROVED\"') WHERE proposal_id=$1", proposalID); err != nil {
			return err
		}
		if err := s.emit(ctx, tx, p.WorkspaceID, "approval.recorded", pr.CorrelationID, now, "coordinator",
			map[string]any{"proposal_id": proposalID, "approval_id": approvalID, "terms_hash": termsHash}); err != nil {
			return err
		}
		raw, _ := json.Marshal(receipt)
		out = &Approval{ApprovalID: approvalID, ProposalID: proposalID, TermsHash: termsHash, Receipt: raw, ExpiresAt: expires}
		return s.audit(ctx, tx, p.WorkspaceID, pr.CorrelationID, p.UserID, "proposal.approve", "ok", now,
			map[string]any{"proposal_id": proposalID, "approval_id": approvalID, "terms_hash": termsHash, "grant_id": g.ID})
	})
	if err != nil {
		return nil, err
	}
	if denied != nil {
		return nil, denied
	}
	return out, nil
}
