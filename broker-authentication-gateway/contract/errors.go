package contract

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
)

// Code is a stable, machine-actionable error code.
type Code string

const (
	// Input and configuration.
	CodeInvalidInput  Code = "INVALID_INPUT"
	CodeConfigInvalid Code = "CONFIG_INVALID"
	CodeUnknownBroker Code = "UNKNOWN_BROKER"
	CodeNotFound      Code = "NOT_FOUND"
	CodeConflict      Code = "CONFLICT"

	// Capabilities and modes.
	CodeModeUnsupported       Code = "MODE_UNSUPPORTED"
	CodeUnsupportedCapability Code = "UNSUPPORTED_CAPABILITY"
	CodeStaleInput            Code = "STALE_INPUT"
	CodeSourceUnavailable     Code = "SOURCE_UNAVAILABLE"

	// Login flow.
	CodeInvalidState        Code = "INVALID_STATE"
	CodeSessionExpired      Code = "SESSION_EXPIRED"
	CodeSessionReplayed     Code = "SESSION_REPLAYED"
	CodeNonceMismatch       Code = "NONCE_MISMATCH"
	CodeCallbackDenied      Code = "CALLBACK_DENIED"
	CodeTokenExchangeFailed Code = "TOKEN_EXCHANGE_FAILED"
	CodeTooManySessions     Code = "TOO_MANY_PENDING_SESSIONS"

	// Access decisions.
	CodeAuthRequired     Code = "AUTH_REQUIRED"
	CodeAuthExpired      Code = "AUTH_EXPIRED"
	CodeAuthRevoked      Code = "AUTH_REVOKED"
	CodeExpiryUnknown    Code = "EXPIRY_UNKNOWN"
	CodeModeMismatch     Code = "MODE_MISMATCH"
	CodeScopeDenied      Code = "SCOPE_DENIED"
	CodeWriteBlocked     Code = "WRITE_BLOCKED"
	CodeHostNotAllowed   Code = "HOST_NOT_ALLOWED"
	CodePermissionDenied Code = "PERMISSION_DENIED"

	// Infrastructure.
	CodeVault    Code = "VAULT_ERROR"
	CodeInternal Code = "INTERNAL_ERROR"
)

// Error is the gateway's structured error. Messages are written to be safe to
// show to an operator: they never contain credentials.
type Error struct {
	Code      Code   `json:"code"`
	Message   string `json:"message"`
	Retryable bool   `json:"retryable"`
	cause     error
}

func (e *Error) Error() string { return fmt.Sprintf("%s: %s", e.Code, e.Message) }

// Unwrap returns the underlying cause, if any.
func (e *Error) Unwrap() error { return e.cause }

// Errorf builds a non-retryable error.
func Errorf(code Code, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...)}
}

// Wrap attaches a cause without putting its text in the message. The cause is
// available through errors.Unwrap for debugging but is never serialised.
func Wrap(code Code, cause error, format string, args ...any) *Error {
	return &Error{Code: code, Message: fmt.Sprintf(format, args...), cause: cause}
}

// AsRetryable marks the error retryable and returns it.
func (e *Error) AsRetryable() *Error { e.Retryable = true; return e }

// CodeOf extracts the code from any error. Unstructured errors map to
// INTERNAL_ERROR, and nil maps to the empty code.
func CodeOf(err error) Code {
	if err == nil {
		return ""
	}
	var e *Error
	if errors.As(err, &e) {
		return e.Code
	}
	return CodeInternal
}

// IsCode reports whether err carries the given code.
func IsCode(err error, code Code) bool { return CodeOf(err) == code }

// schemaOnly is used to read just the version of an incoming document.
type schemaOnly struct {
	SchemaVersion string `json:"schema_version"`
}

type validator interface{ Validate() error }

// Decode strictly decodes and validates a contract document at an ingestion
// boundary. Unknown fields, trailing data, a wrong schema version or a failed
// invariant are all rejected with INVALID_INPUT.
func Decode[T validator](data []byte, wantSchema string) (T, error) {
	var zero T
	var probe schemaOnly
	if err := json.Unmarshal(data, &probe); err != nil {
		return zero, Errorf(CodeInvalidInput, "malformed JSON document")
	}
	if probe.SchemaVersion != wantSchema {
		return zero, Errorf(CodeInvalidInput, "unsupported schema_version %q (want %q)", probe.SchemaVersion, wantSchema)
	}
	var out T
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	if err := dec.Decode(&out); err != nil {
		return zero, Errorf(CodeInvalidInput, "document does not match %s", wantSchema)
	}
	if dec.More() {
		return zero, Errorf(CodeInvalidInput, "unexpected trailing data after %s document", wantSchema)
	}
	if err := out.Validate(); err != nil {
		return zero, err
	}
	return out, nil
}
