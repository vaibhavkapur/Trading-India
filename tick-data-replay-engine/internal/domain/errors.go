// Package domain defines versioned contracts, invariants, error codes, and
// canonical hashing for the Indian Tick Data Replay Engine.
package domain

import (
	"errors"
	"fmt"
)

// Schema versions for all persisted and wire contracts.
const (
	SchemaEventV1      = "trec.event/v1"
	SchemaManifestV1   = "trec.manifest/v1"
	SchemaCursorV1     = "trec.cursor/v1"
	SchemaGapV1        = "trec.gap/v1"
	SchemaFaultPlanV1  = "trec.fault_plan/v1"
	SchemaReportV1     = "trec.report/v1"
	SchemaHealthV1     = "trec.health/v1"
	SchemaMDAEventV1   = "mda.market_event/v1"
	SchemaMDAMapV1     = "mda.instrument_map/v1"
	SchemaBinaryFormat = "trec_bin"
	SchemaJSONLFormat  = "jsonl"
)

// ErrorCode enumerates machine-readable failure categories required across boundaries.
type ErrorCode string

const (
	ErrInvalidInput           ErrorCode = "INVALID_INPUT"
	ErrUnsupportedCapability  ErrorCode = "UNSUPPORTED_CAPABILITY"
	ErrStaleInput             ErrorCode = "STALE_INPUT"
	ErrPermissionDenied       ErrorCode = "PERMISSION_DENIED"
	ErrSourceUnavailable      ErrorCode = "SOURCE_UNAVAILABLE"
	ErrChecksumMismatch       ErrorCode = "CHECKSUM_MISMATCH"
	ErrOrderViolation         ErrorCode = "ORDER_VIOLATION"
	ErrCorruptCheckpoint      ErrorCode = "CORRUPT_CHECKPOINT"
	ErrPrivateCaptureRejected ErrorCode = "PRIVATE_CAPTURE_REJECTED"
)

// EngineError wraps an ErrorCode with a safe, redacted diagnostic message.
type EngineError struct {
	Code    ErrorCode `json:"code"`
	Message string    `json:"message"`
	Detail  string    `json:"detail,omitempty"`
	Cause   error     `json:"-"`
}

func (e *EngineError) Error() string {
	if e.Detail != "" {
		return fmt.Sprintf("%s: %s (%s)", e.Code, e.Message, e.Detail)
	}
	return fmt.Sprintf("%s: %s", e.Code, e.Message)
}

func (e *EngineError) Unwrap() error { return e.Cause }

// NewError creates a structured EngineError with redacted message/detail fields.
func NewError(code ErrorCode, msg string) *EngineError {
	return &EngineError{Code: code, Message: Redact(msg)}
}

// WrapError creates a structured EngineError wrapping an underlying cause.
func WrapError(code ErrorCode, msg string, cause error) *EngineError {
	detail := ""
	if cause != nil {
		detail = Redact(cause.Error())
	}
	return &EngineError{Code: code, Message: Redact(msg), Detail: detail, Cause: cause}
}

// CodeOf extracts the structured ErrorCode from any error, defaulting to SOURCE_UNAVAILABLE.
func CodeOf(err error) ErrorCode {
	if err == nil {
		return ""
	}
	var ee *EngineError
	if errors.As(err, &ee) {
		return ee.Code
	}
	return ErrSourceUnavailable
}
