// Package approval issues and redeems one-use human approvals.
//
// An approval is bound to one proposal and to the exact terms hash the human
// reviewed. The bearer token that redeems it carries an HMAC over the
// approval's fields, so an approval row that is forged or edited in the state
// file fails verification: the secret never leaves the process.
package approval

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
)

const (
	tokenPrefix = "apv1"
	macDomain   = "atp-india.approval.v1"
)

// Service signs and verifies approvals.
type Service struct {
	secret []byte
}

// NewService needs a secret of at least 16 bytes.
func NewService(secret []byte) (*Service, error) {
	if len(secret) < 16 {
		return nil, errors.New("approval secret must be at least 16 bytes")
	}
	return &Service{secret: append([]byte(nil), secret...)}, nil
}

func (s *Service) mac(a *contract.Approval) string {
	msg := strings.Join([]string{
		macDomain,
		"approval_id=" + a.ApprovalID,
		"proposal_id=" + a.ProposalID,
		"terms_hash=" + a.TermsHash,
		"account_id=" + a.AccountID,
		"approver_id=" + a.ApproverID,
		"decision=" + a.Decision,
		"nonce=" + a.Nonce,
		"issued_at_ms=" + strconv.FormatInt(a.IssuedAt.UnixMilli(), 10),
		"expires_at_ms=" + strconv.FormatInt(a.ExpiresAt.UnixMilli(), 10),
	}, "\n")
	h := hmac.New(sha256.New, s.secret)
	h.Write([]byte(msg))
	return hex.EncodeToString(h.Sum(nil))
}

// Issue records a human decision on proposal p. The approval never outlives
// the proposal. A token is returned only for an APPROVE decision.
func (s *Service) Issue(p *contract.OrderProposal, approvalID, approverID, decision string, now time.Time, ttl time.Duration) (contract.Approval, string, error) {
	nonce := make([]byte, 16)
	if _, err := rand.Read(nonce); err != nil {
		return contract.Approval{}, "", err
	}
	expires := now.Add(ttl)
	if p.ExpiresAt.Before(expires) {
		expires = p.ExpiresAt
	}
	a := contract.Approval{
		SchemaVersion: contract.SchemaVersion,
		ApprovalID:    approvalID,
		ProposalID:    p.ProposalID,
		TermsHash:     contract.ComputeTermsHash(p),
		AccountID:     p.AccountID,
		ApproverID:    approverID,
		Decision:      decision,
		Status:        contract.ApprovalIssued,
		Nonce:         hex.EncodeToString(nonce),
		IssuedAt:      now,
		ExpiresAt:     expires,
	}
	if decision != contract.DecisionApprove {
		a.Status = contract.ApprovalRejected
		return a, "", nil
	}
	return a, tokenPrefix + "." + approvalID + "." + s.mac(&a), nil
}

// ParseToken extracts the approval ID from a token without verifying it.
func ParseToken(token string) (approvalID, mac string, ok bool) {
	parts := strings.Split(strings.TrimSpace(token), ".")
	if len(parts) != 3 || parts[0] != tokenPrefix || !contract.ValidID(parts[1]) || len(parts[2]) != 64 {
		return "", "", false
	}
	return parts[1], parts[2], true
}

func deny(code, message string) *contract.Error {
	return contract.E(http.StatusConflict, code, "%s", message)
}

// Verify decides whether token authorises executing p right now. Checks run
// from "is this token genuine" to "is it still usable", so the reported
// reason is the most fundamental one.
func (s *Service) Verify(token string, a *contract.Approval, p *contract.OrderProposal, now time.Time) *contract.Error {
	approvalID, presented, ok := ParseToken(token)
	if !ok || a == nil || approvalID != a.ApprovalID {
		return contract.E(http.StatusForbidden, contract.CodeApprovalInvalid, "approval token is not valid")
	}
	if !hmac.Equal([]byte(presented), []byte(s.mac(a))) {
		return contract.E(http.StatusForbidden, contract.CodeApprovalInvalid, "approval token is not valid")
	}
	if a.ProposalID != p.ProposalID {
		return deny(contract.CodeApprovalProposalMismatch, "this approval was granted for a different proposal")
	}
	if a.Decision != contract.DecisionApprove {
		return deny(contract.CodeApprovalNotGranted, "the proposal was not approved")
	}
	// Recompute from the stored terms rather than trusting the stored hash.
	if live := contract.ComputeTermsHash(p); live != a.TermsHash || p.TermsHash != live {
		return deny(contract.CodeTermsChanged, "the proposal's terms differ from the terms that were approved")
	}
	if a.AccountID != p.AccountID || a.ApproverID != p.PrincipalID {
		return deny(contract.CodeApprovalProposalMismatch, "this approval does not belong to the proposal's account")
	}
	switch a.Status {
	case contract.ApprovalConsumed:
		return deny(contract.CodeApprovalConsumed, "this approval has already been used; an approval authorises one submission")
	case contract.ApprovalRevoked:
		return deny(contract.CodeApprovalRevoked, "this approval was revoked")
	case contract.ApprovalIssued:
	default:
		return deny(contract.CodeApprovalNotGranted, "this approval is not redeemable")
	}
	if !now.Before(a.ExpiresAt) {
		return deny(contract.CodeApprovalExpired, "the approval expired at "+a.ExpiresAt.UTC().Format(time.RFC3339))
	}
	return nil
}

// ExecutionPermit is proof that an approval was verified and consumed. Its
// fields are unexported and only Redeem builds a valid one, and Redeem
// verifies the token first, so code outside this package cannot fabricate the
// right to place an order.
type ExecutionPermit struct {
	valid         bool
	approvalID    string
	termsHash     string
	clientOrderID string
}

// Valid reports whether the permit came from Consume.
func (p ExecutionPermit) Valid() bool { return p.valid }

// TermsHash is the terms the permit authorises.
func (p ExecutionPermit) TermsHash() string { return p.termsHash }

// ClientOrderID is the single order identity the permit authorises.
func (p ExecutionPermit) ClientOrderID() string { return p.clientOrderID }

// ApprovalID names the consumed approval.
func (p ExecutionPermit) ApprovalID() string { return p.approvalID }

// Redeem verifies token again and, only if it still authorises p, marks the
// approval as used and returns the permit for exactly one order. The caller
// must hold the gate lock and must persist the consumed approval before using
// the permit.
func (s *Service) Redeem(token string, a *contract.Approval, p *contract.OrderProposal, now time.Time, executionID, clientOrderID string) (ExecutionPermit, *contract.Error) {
	if err := s.Verify(token, a, p, now); err != nil {
		return ExecutionPermit{}, err
	}
	consumed := now
	a.Status = contract.ApprovalConsumed
	a.ConsumedAt = &consumed
	a.ExecutionID = &executionID
	return ExecutionPermit{valid: true, approvalID: a.ApprovalID, termsHash: a.TermsHash, clientOrderID: clientOrderID}, nil
}
