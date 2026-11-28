package domain

import (
	"errors"
	"fmt"
)

// ErrorCode defines stable machine-readable error codes at ingestion and service boundaries.
type ErrorCode string

const (
	ErrInvalidInput          ErrorCode = "INVALID_INPUT"
	ErrUnsupportedCapability ErrorCode = "UNSUPPORTED_CAPABILITY"
	ErrStaleInput            ErrorCode = "STALE_INPUT"
	ErrPermissionDenied      ErrorCode = "PERMISSION_DENIED"
	ErrSourceUnavailable     ErrorCode = "SOURCE_UNAVAILABLE"
	ErrImmutableRecord       ErrorCode = "IMMUTABLE_RECORD"
	ErrUnsafeWriteBlocked    ErrorCode = "UNSAFE_WRITE_BLOCKED"
	ErrNotFound              ErrorCode = "NOT_FOUND"
	ErrRedactionViolation    ErrorCode = "REDACTION_VIOLATION"
)

// DomainError carries a structured error code, message, optional field, and retryability.
type DomainError struct {
	Code      ErrorCode `json:"code"`
	Message   string    `json:"message"`
	Field     string    `json:"field,omitempty"`
	Retryable bool      `json:"retryable"`
}

func (e *DomainError) Error() string {
	if e.Field != "" {
		return fmt.Sprintf("[%s] %s (field=%s)", e.Code, e.Message, e.Field)
	}
	return fmt.Sprintf("[%s] %s", e.Code, e.Message)
}

// NewError creates a structured DomainError.
func NewError(code ErrorCode, message string) *DomainError {
	return &DomainError{
		Code:      code,
		Message:   message,
		Retryable: code == ErrSourceUnavailable,
	}
}

// NewFieldError creates a structured DomainError referencing a specific field.
func NewFieldError(code ErrorCode, field, message string) *DomainError {
	return &DomainError{
		Code:      code,
		Field:     field,
		Message:   message,
		Retryable: false,
	}
}

// HasCode checks whether err wraps a DomainError with the given code.
func HasCode(err error, code ErrorCode) bool {
	var de *DomainError
	if errors.As(err, &de) {
		return de.Code == code
	}
	return false
}
