package domain

import "fmt"

// ErrorCode defines stable machine-readable error codes across all service boundaries.
type ErrorCode string

const (
	ErrCodeInvalidInput            ErrorCode = "INVALID_INPUT"
	ErrCodeInsufficientBuyingPower ErrorCode = "INSUFFICIENT_BUYING_POWER"
	ErrCodeInsufficientPosition    ErrorCode = "INSUFFICIENT_POSITION"
	ErrCodeInvalidLotSize          ErrorCode = "INVALID_LOT_SIZE"
	ErrCodeInvalidTickSize         ErrorCode = "INVALID_TICK_SIZE"
	ErrCodeMarketClosed            ErrorCode = "MARKET_CLOSED"
	ErrCodeStaleMarketData         ErrorCode = "STALE_MARKET_DATA"
	ErrCodeMissingCapability       ErrorCode = "MISSING_CAPABILITY"
	ErrCodeForbiddenLiveCredential ErrorCode = "FORBIDDEN_LIVE_CREDENTIAL"
	ErrCodePermissionDenied        ErrorCode = "PERMISSION_DENIED"
	ErrCodeUnavailableSource       ErrorCode = "UNAVAILABLE_SOURCE"
	ErrCodeOrderNotFound           ErrorCode = "ORDER_NOT_FOUND"
	ErrCodeAccountNotFound         ErrorCode = "ACCOUNT_NOT_FOUND"
	ErrCodeInstrumentNotFound      ErrorCode = "INSTRUMENT_NOT_FOUND"
	ErrCodeInvalidOrderState       ErrorCode = "INVALID_ORDER_STATE"
	ErrCodeDuplicateID             ErrorCode = "DUPLICATE_ID"
	ErrCodeLedgerInvariant         ErrorCode = "LEDGER_INVARIANT_VIOLATION"
)

// DomainError carries a stable error code, safe message, and structured metadata.
type DomainError struct {
	Code    ErrorCode         `json:"code"`
	Message string            `json:"message"`
	Details map[string]string `json:"details,omitempty"`
}

func (e *DomainError) Error() string {
	return fmt.Sprintf("%s: %s", e.Code, e.Message)
}

// NewError creates a DomainError with optional detail pairs.
func NewError(code ErrorCode, msg string, details map[string]string) *DomainError {
	return &DomainError{
		Code:    code,
		Message: msg,
		Details: details,
	}
}

// IsCode checks whether err is a DomainError matching code.
func IsCode(err error, code ErrorCode) bool {
	if err == nil {
		return false
	}
	de, ok := err.(*DomainError)
	return ok && de.Code == code
}
