// Package contract holds the versioned data contracts that the Broker
// Authentication Gateway publishes to downstream projects.
//
// Every contract carries an explicit schema version and a stable ID. Unknown
// values are represented explicitly (nil pointers or an "unknown" enum value)
// and are never coerced to zero. No contract in this package ever carries a
// credential: tokens, API secrets and broker client IDs live only in the vault.
package contract

import (
	"crypto/sha256"
	"encoding/hex"
	"regexp"
	"slices"
	"strings"
	"time"
)

// Schema versions. Bump the suffix on any breaking change.
const (
	SchemaBrokerAccountRef   = "bag.broker_account_ref/v1"
	SchemaTokenMetadata      = "bag.token_metadata/v1"
	SchemaAuthSession        = "bag.auth_session/v1"
	SchemaScopedHandle       = "bag.scoped_handle/v1"
	SchemaCapabilitySnapshot = "bag.capability_snapshot/v1"
	SchemaAuditEvent         = "bag.audit_event/v1"
	SchemaHealthReport       = "bag.health_report/v1"
)

// Mode is the execution mode shared across the trading-india portfolio.
// There is deliberately no live execution mode.
type Mode string

const (
	ModeFixture      Mode = "fixture"
	ModePaper        Mode = "paper"
	ModeSandbox      Mode = "sandbox"
	ModeLiveReadOnly Mode = "live_read_only"
)

// Modes lists every valid mode.
func Modes() []Mode { return []Mode{ModeFixture, ModePaper, ModeSandbox, ModeLiveReadOnly} }

// Valid reports whether m is a known mode.
func (m Mode) Valid() bool { return slices.Contains(Modes(), m) }

// Offline reports whether the mode must never leave the local machine.
func (m Mode) Offline() bool { return m == ModeFixture || m == ModePaper }

// ParseMode parses a mode string, failing closed on anything unknown.
func ParseMode(s string) (Mode, error) {
	m := Mode(strings.TrimSpace(s))
	if !m.Valid() {
		return "", Errorf(CodeInvalidInput, "unknown mode %q (want fixture, paper, sandbox or live_read_only)", s)
	}
	return m, nil
}

// Broker identifies a supported broker.
type Broker string

const (
	BrokerZerodha Broker = "zerodha"
	BrokerUpstox  Broker = "upstox"
	BrokerGroww   Broker = "groww"
	BrokerDhan    Broker = "dhan"
)

// Brokers lists every broker the gateway knows about.
func Brokers() []Broker { return []Broker{BrokerZerodha, BrokerUpstox, BrokerGroww, BrokerDhan} }

// ParseBroker parses a broker name.
func ParseBroker(s string) (Broker, error) {
	b := Broker(strings.ToLower(strings.TrimSpace(s)))
	if !slices.Contains(Brokers(), b) {
		return "", Errorf(CodeUnknownBroker, "unknown broker %q", s)
	}
	return b, nil
}

// Scope is a gateway-defined permission. Indian brokers do not issue
// fine-grained OAuth scopes, so the gateway classifies every outbound request
// into one of these and enforces them at the transport boundary.
type Scope string

const (
	ScopeProfileRead    Scope = "profile.read"
	ScopePortfolioRead  Scope = "portfolio.read"
	ScopeOrdersRead     Scope = "orders.read"
	ScopeMarketDataRead Scope = "marketdata.read"
	ScopeOrdersWrite    Scope = "orders.write"
)

// Scopes lists every known scope.
func Scopes() []Scope {
	return []Scope{ScopeProfileRead, ScopePortfolioRead, ScopeOrdersRead, ScopeMarketDataRead, ScopeOrdersWrite}
}

// IsWrite reports whether the scope can change broker-side state.
func (s Scope) IsWrite() bool { return s == ScopeOrdersWrite }

// Valid reports whether s is a known scope.
func (s Scope) Valid() bool { return slices.Contains(Scopes(), s) }

// AllowedIn reports whether a scope may ever be granted in a mode. Write scopes
// are never available in live_read_only.
func (s Scope) AllowedIn(m Mode) bool {
	if !s.Valid() || !m.Valid() {
		return false
	}
	return !s.IsWrite() || m != ModeLiveReadOnly
}

// ParseScopes validates and de-duplicates a scope list.
func ParseScopes(in []string) ([]Scope, error) {
	out := make([]Scope, 0, len(in))
	for _, raw := range in {
		s := Scope(strings.TrimSpace(raw))
		if !s.Valid() {
			return nil, Errorf(CodeInvalidInput, "unknown scope %q", raw)
		}
		if !slices.Contains(out, s) {
			out = append(out, s)
		}
	}
	if len(out) == 0 {
		return nil, Errorf(CodeInvalidInput, "at least one scope is required")
	}
	slices.Sort(out)
	return out, nil
}

// BrokerAccountRef is an opaque reference to one of the user's own broker
// accounts. It never contains the broker's client ID; that stays in the vault.
type BrokerAccountRef struct {
	SchemaVersion string    `json:"schema_version"`
	ID            string    `json:"id"`
	Broker        Broker    `json:"broker"`
	Mode          Mode      `json:"mode"`
	Label         string    `json:"label"`
	CreatedAt     time.Time `json:"created_at"`
}

var labelRE = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,31}$`)

// AccountID derives the stable ID for a (broker, mode, label) triple.
func AccountID(b Broker, m Mode, label string) string {
	sum := sha256.Sum256([]byte("bag.account/v1\x00" + string(b) + "\x00" + string(m) + "\x00" + label))
	return "acct_" + hex.EncodeToString(sum[:10])
}

// Validate checks structural invariants.
func (a BrokerAccountRef) Validate() error {
	switch {
	case a.SchemaVersion != SchemaBrokerAccountRef:
		return Errorf(CodeInvalidInput, "broker_account_ref: unsupported schema_version %q", a.SchemaVersion)
	case !slices.Contains(Brokers(), a.Broker):
		return Errorf(CodeUnknownBroker, "broker_account_ref: unknown broker %q", a.Broker)
	case !a.Mode.Valid():
		return Errorf(CodeInvalidInput, "broker_account_ref: unknown mode %q", a.Mode)
	case !labelRE.MatchString(a.Label):
		return Errorf(CodeInvalidInput, "broker_account_ref: label must match %s", labelRE)
	case a.ID != AccountID(a.Broker, a.Mode, a.Label):
		return Errorf(CodeInvalidInput, "broker_account_ref: id does not match broker/mode/label")
	case a.CreatedAt.IsZero():
		return Errorf(CodeInvalidInput, "broker_account_ref: created_at is required")
	}
	return nil
}

// TokenStatus is the stored lifecycle state of a token.
type TokenStatus string

const (
	TokenActive     TokenStatus = "active"
	TokenExpired    TokenStatus = "expired"
	TokenRevoked    TokenStatus = "revoked"
	TokenSuperseded TokenStatus = "superseded"
)

// ExpiryBasis records where expires_at came from.
type ExpiryBasis string

const (
	ExpiryFromBrokerResponse   ExpiryBasis = "broker_response"
	ExpiryFromTokenClaim       ExpiryBasis = "token_claim"
	ExpiryFromDocumentedPolicy ExpiryBasis = "documented_policy"
	ExpiryUserDeclared         ExpiryBasis = "user_declared"
	ExpiryUnknown              ExpiryBasis = "unknown"
)

// TokenSource records how the token was obtained.
type TokenSource string

const (
	SourceRedirectCallback TokenSource = "redirect_callback"
	SourceKeyApproval      TokenSource = "key_approval"
	SourceManualImport     TokenSource = "manual_import"
)

// TokenMetadata describes a token held in the vault. It is safe to log, store
// and publish: the token itself is never part of this contract.
type TokenMetadata struct {
	SchemaVersion string      `json:"schema_version"`
	ID            string      `json:"id"`
	AccountRefID  string      `json:"account_ref_id"`
	Broker        Broker      `json:"broker"`
	Mode          Mode        `json:"mode"`
	Generation    int         `json:"generation"`
	Scopes        []Scope     `json:"scopes"`
	Status        TokenStatus `json:"status"`
	Source        TokenSource `json:"source"`
	// IssuedAt is when the gateway obtained the token (observation time).
	IssuedAt time.Time `json:"issued_at"`
	// IngestedAt is when the metadata was persisted.
	IngestedAt time.Time `json:"ingested_at"`
	// ExpiresAt is nil when unknown; an unknown expiry never authorizes a call.
	ExpiresAt        *time.Time  `json:"expires_at"`
	ExpiryBasis      ExpiryBasis `json:"expiry_basis"`
	StatusChangedAt  *time.Time  `json:"status_changed_at,omitempty"`
	StatusReason     string      `json:"status_reason,omitempty"`
	BrokerRevocation string      `json:"broker_revocation,omitempty"`
}

// Validate checks structural invariants.
func (t TokenMetadata) Validate() error {
	switch {
	case t.SchemaVersion != SchemaTokenMetadata:
		return Errorf(CodeInvalidInput, "token_metadata: unsupported schema_version %q", t.SchemaVersion)
	case !strings.HasPrefix(t.ID, "tok_"):
		return Errorf(CodeInvalidInput, "token_metadata: id must start with tok_")
	case !strings.HasPrefix(t.AccountRefID, "acct_"):
		return Errorf(CodeInvalidInput, "token_metadata: account_ref_id must start with acct_")
	case !slices.Contains(Brokers(), t.Broker):
		return Errorf(CodeUnknownBroker, "token_metadata: unknown broker %q", t.Broker)
	case !t.Mode.Valid():
		return Errorf(CodeInvalidInput, "token_metadata: unknown mode %q", t.Mode)
	case t.Generation < 1:
		return Errorf(CodeInvalidInput, "token_metadata: generation must be >= 1")
	case len(t.Scopes) == 0:
		return Errorf(CodeInvalidInput, "token_metadata: scopes must not be empty")
	case t.IssuedAt.IsZero() || t.IngestedAt.IsZero():
		return Errorf(CodeInvalidInput, "token_metadata: issued_at and ingested_at are required")
	}
	for _, s := range t.Scopes {
		if !s.AllowedIn(t.Mode) {
			return Errorf(CodeInvalidInput, "token_metadata: scope %q is not permitted in mode %q", s, t.Mode)
		}
	}
	switch t.Status {
	case TokenActive, TokenExpired, TokenRevoked, TokenSuperseded:
	default:
		return Errorf(CodeInvalidInput, "token_metadata: unknown status %q", t.Status)
	}
	switch t.ExpiryBasis {
	case ExpiryUnknown:
		if t.ExpiresAt != nil {
			return Errorf(CodeInvalidInput, "token_metadata: expires_at must be null when expiry_basis is unknown")
		}
	case ExpiryFromBrokerResponse, ExpiryFromTokenClaim, ExpiryFromDocumentedPolicy, ExpiryUserDeclared:
		if t.ExpiresAt == nil {
			return Errorf(CodeInvalidInput, "token_metadata: expires_at is required unless expiry_basis is unknown")
		}
	default:
		return Errorf(CodeInvalidInput, "token_metadata: unknown expiry_basis %q", t.ExpiryBasis)
	}
	return nil
}

// UsableAt reports whether the token may authorize a call at now, allowing for
// a safety skew before the recorded expiry. It returns a contract error
// explaining why not.
func (t TokenMetadata) UsableAt(now time.Time, skew time.Duration) error {
	switch t.Status {
	case TokenActive:
	case TokenRevoked:
		return Errorf(CodeAuthRevoked, "token was revoked; the user must reauthorize and access must be re-granted")
	case TokenExpired:
		return Errorf(CodeAuthExpired, "token has expired; the user must reauthorize")
	default:
		return Errorf(CodeAuthRequired, "no active token; the user must authorize")
	}
	if t.ExpiresAt == nil {
		return Errorf(CodeExpiryUnknown, "token expiry is unknown; refusing to use it")
	}
	if !now.Add(skew).Before(*t.ExpiresAt) {
		return Errorf(CodeAuthExpired, "token has expired; the user must reauthorize")
	}
	return nil
}

// SessionStatus is the lifecycle state of a login attempt.
type SessionStatus string

const (
	SessionPending  SessionStatus = "pending"
	SessionConsumed SessionStatus = "consumed"
	SessionExpired  SessionStatus = "expired"
	SessionFailed   SessionStatus = "failed"
)

// AuthSession tracks one user-driven login attempt. Only SHA-256 digests of the
// state and nonce are stored, so a leaked metadata store cannot be replayed.
type AuthSession struct {
	SchemaVersion string        `json:"schema_version"`
	ID            string        `json:"id"`
	AccountRefID  string        `json:"account_ref_id"`
	Broker        Broker        `json:"broker"`
	Mode          Mode          `json:"mode"`
	StateSHA256   string        `json:"state_sha256"`
	NonceSHA256   string        `json:"nonce_sha256"`
	RedirectURI   string        `json:"redirect_uri"`
	Status        SessionStatus `json:"status"`
	CreatedAt     time.Time     `json:"created_at"`
	ExpiresAt     time.Time     `json:"expires_at"`
	FinishedAt    *time.Time    `json:"finished_at,omitempty"`
	// FlowData holds non-secret broker flow identifiers (for example Dhan's
	// consentAppId).
	FlowData map[string]string `json:"flow_data,omitempty"`
}

var sha256HexRE = regexp.MustCompile(`^[0-9a-f]{64}$`)

// Validate checks structural invariants.
func (s AuthSession) Validate() error {
	switch {
	case s.SchemaVersion != SchemaAuthSession:
		return Errorf(CodeInvalidInput, "auth_session: unsupported schema_version %q", s.SchemaVersion)
	case !strings.HasPrefix(s.ID, "ses_"):
		return Errorf(CodeInvalidInput, "auth_session: id must start with ses_")
	case !sha256HexRE.MatchString(s.StateSHA256) || !sha256HexRE.MatchString(s.NonceSHA256):
		return Errorf(CodeInvalidInput, "auth_session: state_sha256 and nonce_sha256 must be hex SHA-256 digests")
	case s.StateSHA256 == s.NonceSHA256:
		return Errorf(CodeInvalidInput, "auth_session: state and nonce must be independent")
	case !s.Mode.Valid():
		return Errorf(CodeInvalidInput, "auth_session: unknown mode %q", s.Mode)
	case s.CreatedAt.IsZero() || !s.ExpiresAt.After(s.CreatedAt):
		return Errorf(CodeInvalidInput, "auth_session: expires_at must be after created_at")
	}
	return nil
}

// HandleStatus is the lifecycle state of a scoped handle.
type HandleStatus string

const (
	HandleActive  HandleStatus = "active"
	HandleRevoked HandleStatus = "revoked"
)

// ScopedHandle is what a downstream adapter holds instead of a token. It names
// an account, a consumer and a subset of scopes. Expiry of the underlying token
// suspends the handle until the user reauthorizes; revocation ends it for good.
type ScopedHandle struct {
	SchemaVersion string       `json:"schema_version"`
	ID            string       `json:"id"`
	AccountRefID  string       `json:"account_ref_id"`
	Broker        Broker       `json:"broker"`
	Mode          Mode         `json:"mode"`
	Consumer      string       `json:"consumer"`
	Scopes        []Scope      `json:"scopes"`
	Status        HandleStatus `json:"status"`
	CreatedAt     time.Time    `json:"created_at"`
	ExpiresAt     *time.Time   `json:"expires_at"`
	RevokedAt     *time.Time   `json:"revoked_at,omitempty"`
	RevokedReason string       `json:"revoked_reason,omitempty"`
}

var consumerRE = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{0,63}$`)

// ValidConsumer reports whether a consumer name is well formed.
func ValidConsumer(s string) bool { return consumerRE.MatchString(s) }

// Validate checks structural invariants.
func (h ScopedHandle) Validate() error {
	switch {
	case h.SchemaVersion != SchemaScopedHandle:
		return Errorf(CodeInvalidInput, "scoped_handle: unsupported schema_version %q", h.SchemaVersion)
	case !strings.HasPrefix(h.ID, "hnd_"):
		return Errorf(CodeInvalidInput, "scoped_handle: id must start with hnd_")
	case !ValidConsumer(h.Consumer):
		return Errorf(CodeInvalidInput, "scoped_handle: consumer must match %s", consumerRE)
	case !h.Mode.Valid():
		return Errorf(CodeInvalidInput, "scoped_handle: unknown mode %q", h.Mode)
	case len(h.Scopes) == 0:
		return Errorf(CodeInvalidInput, "scoped_handle: scopes must not be empty")
	}
	for _, s := range h.Scopes {
		if !s.AllowedIn(h.Mode) {
			return Errorf(CodeInvalidInput, "scoped_handle: scope %q is not permitted in mode %q", s, h.Mode)
		}
	}
	return nil
}

// CapabilityStatus is the outcome of a capability check. "unknown" is a real
// value: it is never treated as supported.
type CapabilityStatus string

const (
	CapabilitySupported   CapabilityStatus = "supported"
	CapabilityUnsupported CapabilityStatus = "unsupported"
	CapabilityNotEntitled CapabilityStatus = "not_entitled"
	CapabilityUnknown     CapabilityStatus = "unknown"
)

// Capability is one observed or documented capability of an account.
type Capability struct {
	Name   string           `json:"name"`
	Status CapabilityStatus `json:"status"`
	// Evidence names where the status came from, for example
	// "broker_api:GET /v2/user/profile", "documented:<url>" or "gateway_policy".
	Evidence string `json:"evidence"`
	Detail   string `json:"detail,omitempty"`
}

// StaticIPEvidence records what is known about the account's static-IP setup.
// The gateway only ever reads this; it never changes broker settings.
type StaticIPEvidence struct {
	// Requirement is "required_for_order_apis", "not_applicable" or "unknown".
	Requirement string `json:"requirement"`
	// Configured is "yes", "no" or "unknown".
	Configured string `json:"configured"`
	// EvidenceSource is "broker_api_read", "user_attestation" or "none".
	EvidenceSource string `json:"evidence_source"`
	// Masked addresses, never the full address.
	PrimaryMasked   string     `json:"primary_masked,omitempty"`
	SecondaryMasked string     `json:"secondary_masked,omitempty"`
	CheckedAt       *time.Time `json:"checked_at"`
	Reference       string     `json:"reference,omitempty"`
	Note            string     `json:"note,omitempty"`
}

// CapabilitySnapshot is a dated, read-only view of what an account can do.
type CapabilitySnapshot struct {
	SchemaVersion string    `json:"schema_version"`
	ID            string    `json:"id"`
	AccountRefID  string    `json:"account_ref_id"`
	Broker        Broker    `json:"broker"`
	Mode          Mode      `json:"mode"`
	TokenID       string    `json:"token_id"`
	ObservedAt    time.Time `json:"observed_at"`
	IngestedAt    time.Time `json:"ingested_at"`
	StaleAfter    time.Time `json:"stale_after"`
	// Source is "fixture", "broker_api" or "documented_default".
	Source       string           `json:"source"`
	Partial      bool             `json:"partial"`
	Capabilities []Capability     `json:"capabilities"`
	StaticIP     StaticIPEvidence `json:"static_ip"`
	Warnings     []string         `json:"warnings,omitempty"`
}

// Lookup returns the named capability.
func (c CapabilitySnapshot) Lookup(name string) (Capability, bool) {
	for _, cp := range c.Capabilities {
		if cp.Name == name {
			return cp, true
		}
	}
	return Capability{}, false
}

// Validate checks structural invariants.
func (c CapabilitySnapshot) Validate() error {
	switch {
	case c.SchemaVersion != SchemaCapabilitySnapshot:
		return Errorf(CodeInvalidInput, "capability_snapshot: unsupported schema_version %q", c.SchemaVersion)
	case !strings.HasPrefix(c.ID, "cap_"):
		return Errorf(CodeInvalidInput, "capability_snapshot: id must start with cap_")
	case c.ObservedAt.IsZero() || c.IngestedAt.IsZero() || c.StaleAfter.IsZero():
		return Errorf(CodeInvalidInput, "capability_snapshot: observed_at, ingested_at and stale_after are required")
	case !c.Mode.Valid():
		return Errorf(CodeInvalidInput, "capability_snapshot: unknown mode %q", c.Mode)
	}
	seen := map[string]bool{}
	for _, cp := range c.Capabilities {
		switch cp.Status {
		case CapabilitySupported, CapabilityUnsupported, CapabilityNotEntitled, CapabilityUnknown:
		default:
			return Errorf(CodeInvalidInput, "capability_snapshot: capability %q has unknown status %q", cp.Name, cp.Status)
		}
		if cp.Name == "" || cp.Evidence == "" {
			return Errorf(CodeInvalidInput, "capability_snapshot: capability name and evidence are required")
		}
		if seen[cp.Name] {
			return Errorf(CodeInvalidInput, "capability_snapshot: duplicate capability %q", cp.Name)
		}
		seen[cp.Name] = true
	}
	return nil
}

// AuditEvent is redacted audit metadata. Detail values are restricted to an
// allowlist of keys by the service and never contain credentials.
type AuditEvent struct {
	SchemaVersion string            `json:"schema_version"`
	Seq           int64             `json:"seq"`
	At            time.Time         `json:"at"`
	CorrelationID string            `json:"correlation_id"`
	Action        string            `json:"action"`
	Outcome       string            `json:"outcome"`
	ErrorCode     Code              `json:"error_code,omitempty"`
	Broker        Broker            `json:"broker,omitempty"`
	Mode          Mode              `json:"mode"`
	AccountRefID  string            `json:"account_ref_id,omitempty"`
	TokenID       string            `json:"token_id,omitempty"`
	HandleID      string            `json:"handle_id,omitempty"`
	Detail        map[string]string `json:"detail,omitempty"`
}

// AccountHealth summarises one account without exposing identifiers beyond the
// opaque reference.
type AccountHealth struct {
	AccountRefID    string      `json:"account_ref_id"`
	Broker          Broker      `json:"broker"`
	AuthState       string      `json:"auth_state"`
	ExpiresAt       *time.Time  `json:"expires_at"`
	ExpiryBasis     ExpiryBasis `json:"expiry_basis,omitempty"`
	SecondsToExpiry *int64      `json:"seconds_to_expiry"`
	ActiveHandles   int         `json:"active_handles"`
	// CapabilityAgeSeconds is nil when no snapshot exists.
	CapabilityAgeSeconds *int64 `json:"capability_age_seconds"`
	CapabilityStale      bool   `json:"capability_stale"`
}

// HealthReport is the gateway's health output.
type HealthReport struct {
	SchemaVersion   string            `json:"schema_version"`
	Status          string            `json:"status"`
	Mode            Mode              `json:"mode"`
	At              time.Time         `json:"at"`
	Components      map[string]string `json:"components"`
	PendingSessions int               `json:"pending_sessions"`
	Accounts        []AccountHealth   `json:"accounts"`
	Notes           []string          `json:"notes,omitempty"`
}
