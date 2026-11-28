package contract

import "fmt"

// Error codes. They are part of the contract: clients branch on Code, never
// on Message.
const (
	// Invalid input.
	CodeInvalidRequest       = "INVALID_REQUEST"
	CodeSchemaUnsupported    = "SCHEMA_VERSION_UNSUPPORTED"
	CodeInvalidField         = "INVALID_FIELD"
	CodeEvidenceDigest       = "EVIDENCE_DIGEST_MISMATCH"
	CodeNotionalMismatch     = "NOTIONAL_MISMATCH"
	CodeTermsHashMismatch    = "TERMS_HASH_MISMATCH"
	CodePayloadTooLarge      = "PAYLOAD_TOO_LARGE"
	CodeEventTypeNotAllowed  = "EVENT_TYPE_NOT_ALLOWED"
	CodeInvalidFixtureChange = "INVALID_FIXTURE_CHANGE"

	// Missing capability.
	CodeModeNotImplemented = "MODE_NOT_IMPLEMENTED"
	CodeNotFound           = "NOT_FOUND"

	// Permissions.
	CodeUnauthenticated  = "UNAUTHENTICATED"
	CodeScopeDenied      = "SCOPE_DENIED"
	CodeAgentMismatch    = "AGENT_MISMATCH"
	CodeAccountMismatch  = "ACCOUNT_MISMATCH"
	CodeApproverMismatch = "APPROVER_MISMATCH"

	// Proposal lifecycle.
	CodeProposalExists     = "PROPOSAL_EXISTS"
	CodeProposalExpired    = "PROPOSAL_EXPIRED"
	CodeProposalSuperseded = "PROPOSAL_SUPERSEDED"
	CodeProposalSubmitted  = "PROPOSAL_ALREADY_SUBMITTED"
	CodePolicyNotPassed    = "POLICY_NOT_PASSED"
	CodeAlreadyDecided     = "ALREADY_DECIDED"

	// Approval redemption.
	CodeApprovalInvalid          = "APPROVAL_INVALID"
	CodeApprovalProposalMismatch = "APPROVAL_PROPOSAL_MISMATCH"
	CodeApprovalNotGranted       = "APPROVAL_NOT_GRANTED"
	CodeApprovalExpired          = "APPROVAL_EXPIRED"
	CodeApprovalConsumed         = "APPROVAL_CONSUMED"
	CodeApprovalRevoked          = "APPROVAL_REVOKED"
	CodeTermsChanged             = "TERMS_CHANGED"
	CodePolicyDenied             = "POLICY_DENIED"

	// Unavailable dependencies. The gate fails closed on all of them.
	CodeAuditUnavailable = "AUDIT_UNAVAILABLE"
	CodeAuditChainBroken = "AUDIT_CHAIN_BROKEN"
	CodeStatePersist     = "STATE_PERSIST_FAILED"
	CodeSourceUnavail    = "SOURCE_UNAVAILABLE"
	CodeInternal         = "INTERNAL"
)

// Error is a typed failure that maps onto an HTTP status and a stable code.
type Error struct {
	Status  int            `json:"-"`
	Code    string         `json:"code"`
	Message string         `json:"message"`
	Details map[string]any `json:"details,omitempty"`
}

func (e *Error) Error() string { return e.Code + ": " + e.Message }

// E builds an Error.
func E(status int, code, format string, args ...any) *Error {
	return &Error{Status: status, Code: code, Message: fmt.Sprintf(format, args...)}
}

// With attaches a detail and returns the same error.
func (e *Error) With(key string, value any) *Error {
	if e.Details == nil {
		e.Details = map[string]any{}
	}
	e.Details[key] = value
	return e
}
