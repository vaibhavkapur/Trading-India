package domain

import (
	"fmt"
	"net/http"
)

// ErrorCode enumerates structured contract error codes across ingestion, risk, auth and execution boundaries.
type ErrorCode string

const (
	ErrInvalidInput          ErrorCode = "INVALID_INPUT"
	ErrUnsupportedCapability ErrorCode = "UNSUPPORTED_CAPABILITY"
	ErrStaleInput            ErrorCode = "STALE_INPUT"
	ErrUnauthorized          ErrorCode = "UNAUTHORIZED"
	ErrForbiddenAccount      ErrorCode = "FORBIDDEN_ACCOUNT_ACCESS"
	ErrSourceUnavailable     ErrorCode = "SOURCE_UNAVAILABLE"
	ErrLiveWriteUnavailable  ErrorCode = "LIVE_WRITE_UNAVAILABLE"
	ErrPreviewTermsMutated   ErrorCode = "PREVIEW_TERMS_MUTATED"
	ErrApprovalExpired       ErrorCode = "APPROVAL_EXPIRED"
	ErrApprovalAlreadyUsed   ErrorCode = "APPROVAL_ALREADY_USED"
	ErrRiskCheckFailed       ErrorCode = "RISK_CHECK_FAILED"
	ErrValidationFailed      ErrorCode = "VALIDATION_FAILED"
	ErrSessionClosed         ErrorCode = "SESSION_CLOSED"
	ErrRateLimited           ErrorCode = "RATE_LIMITED"
	ErrNotFound              ErrorCode = "NOT_FOUND"
)

// DomainError is a structured, JSON-serializable boundary error.
type DomainError struct {
	Code    ErrorCode `json:"code"`
	Message string    `json:"message"`
	Field   string    `json:"field,omitempty"`
	Detail  string    `json:"detail,omitempty"`
}

func (e *DomainError) Error() string {
	if e.Field != "" {
		return fmt.Sprintf("%s (%s): %s", e.Code, e.Field, e.Message)
	}
	return fmt.Sprintf("%s: %s", e.Code, e.Message)
}

// NewError builds a DomainError.
func NewError(code ErrorCode, message string) *DomainError {
	return &DomainError{Code: code, Message: message}
}

// NewFieldError builds a field-attributed DomainError.
func NewFieldError(code ErrorCode, field, message string) *DomainError {
	return &DomainError{Code: code, Field: field, Message: message}
}

// HTTPStatus maps a DomainError code to an appropriate HTTP status code.
func HTTPStatus(code ErrorCode) int {
	switch code {
	case ErrInvalidInput, ErrValidationFailed, ErrRiskCheckFailed:
		return http.StatusBadRequest
	case ErrUnauthorized:
		return http.StatusUnauthorized
	case ErrForbiddenAccount, ErrLiveWriteUnavailable:
		return http.StatusForbidden
	case ErrNotFound:
		return http.StatusNotFound
	case ErrPreviewTermsMutated, ErrApprovalExpired, ErrApprovalAlreadyUsed, ErrStaleInput, ErrSessionClosed:
		return http.StatusConflict
	case ErrUnsupportedCapability:
		return http.StatusNotImplemented
	case ErrRateLimited:
		return http.StatusTooManyRequests
	case ErrSourceUnavailable:
		return http.StatusServiceUnavailable
	default:
		return http.StatusInternalServerError
	}
}
