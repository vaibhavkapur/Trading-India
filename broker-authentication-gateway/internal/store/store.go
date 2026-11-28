// Package store persists the gateway's metadata: account references, login
// sessions, token metadata, scoped handles, capability snapshots and the audit
// trail. It never sees a credential; those live in the vault.
package store

import (
	"context"
	"errors"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

// ErrNotFound is returned when a record does not exist.
var ErrNotFound = errors.New("store: not found")

// Store is the metadata persistence contract. Every implementation must pass
// the conformance suite in the storetest package.
type Store interface {
	PutAccount(ctx context.Context, a contract.BrokerAccountRef) error
	GetAccount(ctx context.Context, id string) (contract.BrokerAccountRef, error)
	ListAccounts(ctx context.Context) ([]contract.BrokerAccountRef, error)

	CreateSession(ctx context.Context, s contract.AuthSession) error
	GetSessionByState(ctx context.Context, stateSHA256 string) (contract.AuthSession, error)
	GetSessionByNonce(ctx context.Context, nonceSHA256 string) (contract.AuthSession, error)
	// FinishSession moves a pending session to a terminal status. It reports
	// false when the session was not pending, which is how replays are caught.
	FinishSession(ctx context.Context, id string, to contract.SessionStatus, at time.Time) (bool, error)
	// CountPendingSessions counts pending sessions that have not yet expired.
	CountPendingSessions(ctx context.Context, now time.Time) (int, error)
	// PruneSessions deletes sessions whose expiry is before the cutoff.
	PruneSessions(ctx context.Context, before time.Time) (int, error)

	// PutToken inserts new token metadata. Reusing an ID is a conflict.
	PutToken(ctx context.Context, t contract.TokenMetadata) error
	GetToken(ctx context.Context, id string) (contract.TokenMetadata, error)
	// CurrentToken returns the highest-generation token for an account.
	CurrentToken(ctx context.Context, accountRefID string) (contract.TokenMetadata, error)
	ListTokens(ctx context.Context) ([]contract.TokenMetadata, error)
	// TransitionToken changes a token's status only if it is currently in one
	// of the from statuses, and reports whether it did.
	TransitionToken(ctx context.Context, id string, from []contract.TokenStatus, tr TokenTransition) (bool, error)

	PutHandle(ctx context.Context, h contract.ScopedHandle) error
	GetHandle(ctx context.Context, id string) (contract.ScopedHandle, error)
	// ListHandles lists handles for an account, or all handles when the ID is
	// empty.
	ListHandles(ctx context.Context, accountRefID string) ([]contract.ScopedHandle, error)
	RevokeHandle(ctx context.Context, id string, at time.Time, reason string) (bool, error)
	RevokeHandlesForAccount(ctx context.Context, accountRefID string, at time.Time, reason string) (int, error)

	PutCapabilitySnapshot(ctx context.Context, c contract.CapabilitySnapshot) error
	LatestCapabilitySnapshot(ctx context.Context, accountRefID string) (contract.CapabilitySnapshot, error)
	// DeleteCapabilitySnapshots removes every snapshot for an account.
	DeleteCapabilitySnapshots(ctx context.Context, accountRefID string) error

	PutStaticIPAttestation(ctx context.Context, accountRefID string, e contract.StaticIPEvidence) error
	GetStaticIPAttestation(ctx context.Context, accountRefID string) (contract.StaticIPEvidence, error)

	// AppendAudit assigns the next sequence number and stores the event.
	AppendAudit(ctx context.Context, e contract.AuditEvent) (contract.AuditEvent, error)
	// ListAudit returns events with a sequence number above afterSeq, oldest
	// first, up to limit.
	ListAudit(ctx context.Context, afterSeq int64, limit int) ([]contract.AuditEvent, error)

	Ping(ctx context.Context) error
	// Kind names the implementation, for health output.
	Kind() string
	Close() error
}

// TokenTransition describes a token status change.
type TokenTransition struct {
	To               contract.TokenStatus
	At               time.Time
	Reason           string
	BrokerRevocation string
}

// Clone helpers. Stores hand out and keep copies so callers cannot alias
// internal state.

func cloneTime(t *time.Time) *time.Time {
	if t == nil {
		return nil
	}
	c := *t
	return &c
}

func cloneMap(m map[string]string) map[string]string {
	if m == nil {
		return nil
	}
	c := make(map[string]string, len(m))
	for k, v := range m {
		c[k] = v
	}
	return c
}

// CloneToken deep-copies token metadata.
func CloneToken(t contract.TokenMetadata) contract.TokenMetadata {
	t.Scopes = append([]contract.Scope(nil), t.Scopes...)
	t.ExpiresAt = cloneTime(t.ExpiresAt)
	t.StatusChangedAt = cloneTime(t.StatusChangedAt)
	return t
}

// CloneSession deep-copies a session.
func CloneSession(s contract.AuthSession) contract.AuthSession {
	s.FinishedAt = cloneTime(s.FinishedAt)
	s.FlowData = cloneMap(s.FlowData)
	return s
}

// CloneHandle deep-copies a handle.
func CloneHandle(h contract.ScopedHandle) contract.ScopedHandle {
	h.Scopes = append([]contract.Scope(nil), h.Scopes...)
	h.ExpiresAt = cloneTime(h.ExpiresAt)
	h.RevokedAt = cloneTime(h.RevokedAt)
	return h
}

// CloneSnapshot deep-copies a capability snapshot.
func CloneSnapshot(c contract.CapabilitySnapshot) contract.CapabilitySnapshot {
	c.Capabilities = append([]contract.Capability(nil), c.Capabilities...)
	c.Warnings = append([]string(nil), c.Warnings...)
	c.StaticIP.CheckedAt = cloneTime(c.StaticIP.CheckedAt)
	return c
}

// CloneAudit deep-copies an audit event.
func CloneAudit(e contract.AuditEvent) contract.AuditEvent {
	e.Detail = cloneMap(e.Detail)
	return e
}
