package domain

import "fmt"

// ErrorCode defines the explicit failure taxonomy for the smart order router.
type ErrorCode string

const (
	ErrInvalidInput            ErrorCode = "ERR_INVALID_INPUT"
	ErrUnsupportedMode         ErrorCode = "ERR_UNSUPPORTED_MODE"
	ErrPermissionDenied        ErrorCode = "ERR_PERMISSION_DENIED"
	ErrMissingCapability       ErrorCode = "ERR_MISSING_CAPABILITY"
	ErrStaleQuote              ErrorCode = "ERR_STALE_QUOTE"
	ErrMissingQuote            ErrorCode = "ERR_MISSING_QUOTE"
	ErrUnknownValue            ErrorCode = "ERR_UNKNOWN_VALUE"
	ErrMissingFeeSchedule      ErrorCode = "ERR_MISSING_FEE_SCHEDULE"
	ErrInsufficientMargin      ErrorCode = "ERR_INSUFFICIENT_MARGIN"
	ErrSourceUnavailable       ErrorCode = "ERR_SOURCE_UNAVAILABLE"
	ErrBrokerUnhealthy         ErrorCode = "ERR_BROKER_UNHEALTHY"
	ErrRateLimitExceeded       ErrorCode = "ERR_RATE_LIMIT_EXCEEDED"
	ErrRateLimitEvasionBlocked ErrorCode = "ERR_RATE_LIMIT_EVASION_BLOCKED"
	ErrNoEligibleRoute         ErrorCode = "ERR_NO_ELIGIBLE_ROUTE"
	ErrAmbiguousAckNoReroute   ErrorCode = "ERR_AMBIGUOUS_ACK_NO_REROUTE"
	ErrDispatchFailed          ErrorCode = "ERR_DISPATCH_FAILED"
	ErrDeadlineExceeded        ErrorCode = "ERR_DEADLINE_EXCEEDED"
)

// RouterError carries a typed error code and redacted diagnostic message.
type RouterError struct {
	Code    ErrorCode `json:"code"`
	Message string    `json:"message"`
}

func (e *RouterError) Error() string {
	return fmt.Sprintf("%s: %s", e.Code, e.Message)
}

func NewError(code ErrorCode, msg string) *RouterError {
	return &RouterError{Code: code, Message: msg}
}
