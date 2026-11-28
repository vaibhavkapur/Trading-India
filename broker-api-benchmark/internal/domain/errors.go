package domain

import (
	"errors"
	"fmt"
)

// ErrorCode is a stable, machine-readable reason for rejecting an input or
// refusing to run. Codes are part of the public contract.
type ErrorCode string

const (
	// CodeInvalidInput: malformed or out-of-range input.
	CodeInvalidInput ErrorCode = "INVALID_INPUT"
	// CodeUnsupportedSchema: document carries an unknown schema version.
	CodeUnsupportedSchema ErrorCode = "UNSUPPORTED_SCHEMA_VERSION"
	// CodeUnsupportedCapability: the request is understood but deliberately not
	// offered (for example a live websocket decoder or a write endpoint).
	CodeUnsupportedCapability ErrorCode = "UNSUPPORTED_CAPABILITY"
	// CodeMissingCapability: a broker or instrument lacks what the plan needs.
	CodeMissingCapability ErrorCode = "MISSING_CAPABILITY"
	// CodeUnverifiedCapability: a broker endpoint has not been checked against
	// official documentation and may therefore not be used against live hosts.
	CodeUnverifiedCapability ErrorCode = "UNVERIFIED_CAPABILITY"
	// CodeStaleInput: an effective-dated input does not cover the run.
	CodeStaleInput ErrorCode = "STALE_INPUT"
	// CodePermissionDenied: missing consent, scope or entitlement.
	CodePermissionDenied ErrorCode = "PERMISSION_DENIED"
	// CodeSourceUnavailable: a required input source could not be read.
	CodeSourceUnavailable ErrorCode = "SOURCE_UNAVAILABLE"
	// CodeRateBudgetExceeded: the plan would exceed a documented rate budget.
	CodeRateBudgetExceeded ErrorCode = "RATE_BUDGET_EXCEEDED"
	// CodeWriteBlocked: a non-allowlisted (possibly mutating) request was
	// stopped at the transport boundary.
	CodeWriteBlocked ErrorCode = "WRITE_BLOCKED"
	// CodeHostNotAllowed: a request targeted a host outside the allowlist.
	CodeHostNotAllowed ErrorCode = "HOST_NOT_ALLOWED"
	// CodeRunExists: a run directory already holds a completed run.
	CodeRunExists ErrorCode = "RUN_EXISTS"
	// CodeInternal: an invariant was violated.
	CodeInternal ErrorCode = "INTERNAL"
)

// Error is the error type used at every validation and service boundary.
type Error struct {
	Code    ErrorCode
	Field   string
	Message string
}

func (e *Error) Error() string {
	if e.Field != "" {
		return fmt.Sprintf("%s: %s: %s", e.Code, e.Field, e.Message)
	}
	return fmt.Sprintf("%s: %s", e.Code, e.Message)
}

// E builds an Error.
func E(code ErrorCode, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...)}
}

// EF builds an Error that names the offending field.
func EF(code ErrorCode, field, format string, args ...any) *Error {
	return &Error{Code: code, Field: field, Message: fmt.Sprintf(format, args...)}
}

// CodeOf extracts the ErrorCode from err, or "" when err is not a domain error.
func CodeOf(err error) ErrorCode {
	var de *Error
	if errors.As(err, &de) {
		return de.Code
	}
	return ""
}
