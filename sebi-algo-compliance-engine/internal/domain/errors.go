package domain

import (
	"errors"
	"fmt"
)

// ErrorCode is a stable machine-readable code for validation, policy,
// capability, freshness, permission, rate-limit, and integrity failures.
type ErrorCode string

const (
	CodeInvalidInput             ErrorCode = "ERR_INVALID_INPUT"
	CodeMissingCapability        ErrorCode = "ERR_MISSING_CAPABILITY"
	CodeUnsupportedCapability    ErrorCode = "ERR_UNSUPPORTED_CAPABILITY"
	CodeStaleInput               ErrorCode = "ERR_STALE_INPUT"
	CodePolicyMissing            ErrorCode = "ERR_POLICY_MISSING"
	CodePolicyExpired            ErrorCode = "ERR_POLICY_EXPIRED"
	CodePolicyStale              ErrorCode = "ERR_POLICY_STALE"
	CodePermissionDenied         ErrorCode = "ERR_PERMISSION_DENIED"
	CodeAuthInvalid              ErrorCode = "ERR_AUTH_INVALID"
	CodeStaticIPRequired         ErrorCode = "ERR_STATIC_IP_REQUIRED"
	CodeStaticIPMismatch         ErrorCode = "ERR_STATIC_IP_MISMATCH"
	CodeAlgoRegistrationRequired ErrorCode = "ERR_ALGO_REGISTRATION_REQUIRED"
	CodeAlgoTagRequired          ErrorCode = "ERR_ALGO_TAG_REQUIRED"
	CodeSegmentNotEligible       ErrorCode = "ERR_SEGMENT_NOT_ELIGIBLE"
	CodeOrderTypeNotAllowed      ErrorCode = "ERR_ORDER_TYPE_NOT_ALLOWED"
	CodeInstrumentInactive       ErrorCode = "ERR_INSTRUMENT_INACTIVE"
	CodePriceTickInvalid         ErrorCode = "ERR_PRICE_TICK_INVALID"
	CodeLotSizeInvalid           ErrorCode = "ERR_LOT_SIZE_INVALID"
	CodeRateLimitExceeded        ErrorCode = "ERR_RATE_LIMIT_EXCEEDED"
	CodeCrossBrokerLimitExceeded ErrorCode = "ERR_CROSS_BROKER_LIMIT_EXCEEDED"
	CodeKillSwitchActive         ErrorCode = "ERR_KILL_SWITCH_ACTIVE"
	CodeWriteBlockedInMode       ErrorCode = "ERR_WRITE_BLOCKED_IN_MODE"
	CodeSandboxUnsupported       ErrorCode = "ERR_SANDBOX_UNSUPPORTED"
	CodeSourceUnavailable        ErrorCode = "ERR_SOURCE_UNAVAILABLE"
	CodeAuditIntegrityFailed     ErrorCode = "ERR_AUDIT_INTEGRITY_FAILED"
	CodePolicySignatureInvalid   ErrorCode = "ERR_POLICY_SIGNATURE_INVALID"
)

// DomainError carries a stable ErrorCode alongside human-readable context.
type DomainError struct {
	Code    ErrorCode `json:"code"`
	Message string    `json:"message"`
	Field   string    `json:"field,omitempty"`
	Cause   error     `json:"-"`
}

func (e *DomainError) Error() string {
	if e.Field != "" {
		return fmt.Sprintf("%s (%s): %s", e.Code, e.Field, e.Message)
	}
	return fmt.Sprintf("%s: %s", e.Code, e.Message)
}

func (e *DomainError) Unwrap() error { return e.Cause }

// NewError builds a DomainError with the given code and formatted message.
func NewError(code ErrorCode, format string, args ...any) *DomainError {
	return &DomainError{
		Code:    code,
		Message: fmt.Sprintf(format, args...),
	}
}

// FieldError builds a DomainError tied to a specific contract field.
func FieldError(code ErrorCode, field, format string, args ...any) *DomainError {
	return &DomainError{
		Code:    code,
		Field:   field,
		Message: fmt.Sprintf(format, args...),
	}
}

// WrapError wraps an underlying error with a stable ErrorCode.
func WrapError(code ErrorCode, cause error, format string, args ...any) *DomainError {
	return &DomainError{
		Code:    code,
		Message: fmt.Sprintf(format, args...),
		Cause:   cause,
	}
}

// CodeOf extracts the stable ErrorCode from an error, defaulting to CodeSourceUnavailable.
func CodeOf(err error) ErrorCode {
	if err == nil {
		return ""
	}
	var de *DomainError
	if errors.As(err, &de) {
		return de.Code
	}
	return CodeSourceUnavailable
}
