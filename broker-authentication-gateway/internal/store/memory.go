package store

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/vault"
)

const stateSchema = "bag.store/v1"

// state is everything except the audit trail. It is what the file store
// snapshots to disk.
type state struct {
	Schema       string                                 `json:"schema"`
	Mode         contract.Mode                          `json:"mode,omitempty"`
	Accounts     map[string]contract.BrokerAccountRef   `json:"accounts"`
	Sessions     map[string]contract.AuthSession        `json:"sessions"`
	Tokens       map[string]contract.TokenMetadata      `json:"tokens"`
	Handles      map[string]contract.ScopedHandle       `json:"handles"`
	Snapshots    map[string]contract.CapabilitySnapshot `json:"capability_snapshots"`
	Attestations map[string]contract.StaticIPEvidence   `json:"static_ip_attestations"`
	// SnapshotSeq records the order snapshots were stored in, so that two
	// snapshots observed at the same instant still have a defined latest.
	SnapshotSeq     map[string]int64 `json:"capability_snapshot_seq,omitempty"`
	NextSnapshotSeq int64            `json:"next_capability_snapshot_seq,omitempty"`
}

// newerSnapshot reports whether a is more recent than b: observed later, or
// observed at the same instant and stored later.
func (st *state) newerSnapshot(a, b contract.CapabilitySnapshot) bool {
	if !a.ObservedAt.Equal(b.ObservedAt) {
		return a.ObservedAt.After(b.ObservedAt)
	}
	if sa, sb := st.SnapshotSeq[a.ID], st.SnapshotSeq[b.ID]; sa != sb {
		return sa > sb
	}
	return a.ID > b.ID
}

func newState() state {
	return state{
		Schema:       stateSchema,
		Accounts:     map[string]contract.BrokerAccountRef{},
		Sessions:     map[string]contract.AuthSession{},
		Tokens:       map[string]contract.TokenMetadata{},
		Handles:      map[string]contract.ScopedHandle{},
		Snapshots:    map[string]contract.CapabilitySnapshot{},
		Attestations: map[string]contract.StaticIPEvidence{},
	}
}

// Memory is the in-process Store. With a directory it also persists: state is
// snapshotted atomically to state.json after every change and audit events are
// appended to audit.jsonl.
type Memory struct {
	mu sync.Mutex
	// mode is the only mode whose records are accepted; empty (NewMemory)
	// accepts any.
	mode   contract.Mode
	st     state
	audit  []contract.AuditEvent
	seq    int64
	dir    string
	auditF *os.File
	unlock func()
	closed bool
}

// checkMode refuses a record that belongs to another mode. Stores are one per
// mode; the service checks this too, and the store checks again so that a bug
// above it cannot mix modes.
func checkMode(want contract.Mode, kind, id string, got contract.Mode) error {
	if want != "" && got != want {
		return contract.Errorf(contract.CodeModeMismatch, "store: %s %s belongs to mode %q, not %q", kind, id, got, want)
	}
	return nil
}

// NewMemory returns a non-persistent store that is not bound to a mode.
func NewMemory() *Memory { return &Memory{st: newState()} }

// NewMemoryFor returns a non-persistent store that accepts only one mode's
// records.
func NewMemoryFor(mode contract.Mode) *Memory {
	m := NewMemory()
	m.mode = mode
	m.st.Mode = mode
	return m
}

// OpenFile opens a persistent store in dir for one mode. It takes an exclusive
// lock on the directory and refuses data written for any other mode.
func OpenFile(dir string, mode contract.Mode) (*Memory, error) {
	if !mode.Valid() {
		return nil, contract.Errorf(contract.CodeConfigInvalid, "store: unknown mode %q", mode)
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, contract.Wrap(contract.CodeInternal, err, "store: cannot create data directory")
	}
	unlock, err := lockDir(dir)
	if err != nil {
		return nil, err
	}
	m := &Memory{st: newState(), dir: dir, unlock: unlock, mode: mode}
	m.st.Mode = mode
	if err := m.load(mode); err != nil {
		unlock()
		return nil, err
	}
	m.auditF, err = os.OpenFile(filepath.Join(dir, "audit.jsonl"), os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)
	if err != nil {
		unlock()
		return nil, contract.Wrap(contract.CodeInternal, err, "store: cannot open audit log")
	}
	return m, nil
}

func (m *Memory) load(mode contract.Mode) error {
	data, err := os.ReadFile(filepath.Join(m.dir, "state.json"))
	if err == nil {
		st := newState()
		if err := json.Unmarshal(data, &st); err != nil {
			return contract.Errorf(contract.CodeInternal, "store: state.json is corrupt")
		}
		if st.Schema != stateSchema {
			return contract.Errorf(contract.CodeInternal, "store: unsupported state schema %q", st.Schema)
		}
		if st.Mode != mode {
			return contract.Errorf(contract.CodeModeMismatch, "store: data directory belongs to mode %q, not %q", st.Mode, mode)
		}
		if err := validateState(st, mode); err != nil {
			return err
		}
		// A hand-edited file may have dropped a section; keep the maps usable.
		fresh := newState()
		if st.Accounts == nil {
			st.Accounts = fresh.Accounts
		}
		if st.Sessions == nil {
			st.Sessions = fresh.Sessions
		}
		if st.Tokens == nil {
			st.Tokens = fresh.Tokens
		}
		if st.Handles == nil {
			st.Handles = fresh.Handles
		}
		if st.Snapshots == nil {
			st.Snapshots = fresh.Snapshots
		}
		if st.Attestations == nil {
			st.Attestations = fresh.Attestations
		}
		m.st = st
	} else if !errors.Is(err, os.ErrNotExist) {
		return contract.Wrap(contract.CodeInternal, err, "store: cannot read state.json")
	}

	fh, err := os.Open(filepath.Join(m.dir, "audit.jsonl"))
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return contract.Wrap(contract.CodeInternal, err, "store: cannot read audit log")
	}
	defer fh.Close()
	sc := bufio.NewScanner(fh)
	sc.Buffer(make([]byte, 0, 64*1024), 1024*1024)
	for sc.Scan() {
		var e contract.AuditEvent
		if err := json.Unmarshal(sc.Bytes(), &e); err != nil {
			// A torn final line after a crash is tolerated; anything else in
			// the trail is kept.
			continue
		}
		m.audit = append(m.audit, e)
		if e.Seq > m.seq {
			m.seq = e.Seq
		}
	}
	return nil
}

// validateState rejects stored documents that fail their contract or belong to
// another mode. A sandbox data directory cannot be opened as live.
func validateState(st state, mode contract.Mode) error {
	bad := func(kind, id string, err error) error {
		if contract.IsCode(err, contract.CodeModeMismatch) {
			return err
		}
		return contract.Errorf(contract.CodeInternal, "store: stored %s %s is invalid: %v", kind, id, err)
	}
	wrongMode := func(kind, id string, got contract.Mode) error {
		return contract.Errorf(contract.CodeModeMismatch, "store: stored %s %s belongs to mode %q, not %q", kind, id, got, mode)
	}
	for id, a := range st.Accounts {
		if err := a.Validate(); err != nil {
			return bad("account", id, err)
		}
		if a.Mode != mode {
			return wrongMode("account", id, a.Mode)
		}
	}
	for id, t := range st.Tokens {
		if err := t.Validate(); err != nil {
			return bad("token", id, err)
		}
		if t.Mode != mode {
			return wrongMode("token", id, t.Mode)
		}
	}
	for id, h := range st.Handles {
		if err := h.Validate(); err != nil {
			return bad("handle", id, err)
		}
		if h.Mode != mode {
			return wrongMode("handle", id, h.Mode)
		}
	}
	for id, s := range st.Sessions {
		if err := s.Validate(); err != nil {
			return bad("session", id, err)
		}
		if s.Mode != mode {
			return wrongMode("session", id, s.Mode)
		}
	}
	for id, c := range st.Snapshots {
		if err := c.Validate(); err != nil {
			return bad("capability snapshot", id, err)
		}
		if c.Mode != mode {
			return wrongMode("capability snapshot", id, c.Mode)
		}
	}
	return nil
}

// save snapshots state to disk. Callers hold the lock.
func (m *Memory) save() error {
	if m.dir == "" {
		return nil
	}
	data, err := json.MarshalIndent(m.st, "", "  ")
	if err != nil {
		return contract.Wrap(contract.CodeInternal, err, "store: cannot encode state")
	}
	return vault.WriteFileAtomic(filepath.Join(m.dir, "state.json"), data, 0o600)
}

func (m *Memory) check() error {
	if m.closed {
		return contract.Errorf(contract.CodeInternal, "store: closed")
	}
	return nil
}

// Kind implements Store.
func (m *Memory) Kind() string {
	if m.dir == "" {
		return "memory"
	}
	return "file"
}

// Ping implements Store.
func (m *Memory) Ping(context.Context) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	return m.check()
}

// Close implements Store.
func (m *Memory) Close() error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed {
		return nil
	}
	m.closed = true
	var err error
	if m.auditF != nil {
		err = m.auditF.Close()
	}
	if m.unlock != nil {
		m.unlock()
	}
	return err
}

// PutAccount implements Store.
func (m *Memory) PutAccount(_ context.Context, a contract.BrokerAccountRef) error {
	if err := a.Validate(); err != nil {
		return err
	}
	if err := checkMode(m.mode, "account", a.ID, a.Mode); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return err
	}
	if prev, ok := m.st.Accounts[a.ID]; ok {
		a.CreatedAt = prev.CreatedAt
	}
	m.st.Accounts[a.ID] = a
	return m.save()
}

// GetAccount implements Store.
func (m *Memory) GetAccount(_ context.Context, id string) (contract.BrokerAccountRef, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	a, ok := m.st.Accounts[id]
	if !ok {
		return contract.BrokerAccountRef{}, ErrNotFound
	}
	return a, nil
}

// ListAccounts implements Store.
func (m *Memory) ListAccounts(context.Context) ([]contract.BrokerAccountRef, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := make([]contract.BrokerAccountRef, 0, len(m.st.Accounts))
	for _, a := range m.st.Accounts {
		out = append(out, a)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out, nil
}

// CreateSession implements Store.
func (m *Memory) CreateSession(_ context.Context, s contract.AuthSession) error {
	if err := s.Validate(); err != nil {
		return err
	}
	if err := checkMode(m.mode, "session", s.ID, s.Mode); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return err
	}
	if _, ok := m.st.Sessions[s.ID]; ok {
		return contract.Errorf(contract.CodeConflict, "store: session already exists")
	}
	for _, other := range m.st.Sessions {
		if other.StateSHA256 == s.StateSHA256 || other.NonceSHA256 == s.NonceSHA256 {
			return contract.Errorf(contract.CodeConflict, "store: session state or nonce already in use")
		}
	}
	m.st.Sessions[s.ID] = CloneSession(s)
	return m.save()
}

// GetSessionByState implements Store.
func (m *Memory) GetSessionByState(_ context.Context, sum string) (contract.AuthSession, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, s := range m.st.Sessions {
		if s.StateSHA256 == sum {
			return CloneSession(s), nil
		}
	}
	return contract.AuthSession{}, ErrNotFound
}

// GetSessionByNonce implements Store.
func (m *Memory) GetSessionByNonce(_ context.Context, sum string) (contract.AuthSession, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, s := range m.st.Sessions {
		if s.NonceSHA256 == sum {
			return CloneSession(s), nil
		}
	}
	return contract.AuthSession{}, ErrNotFound
}

// FinishSession implements Store.
func (m *Memory) FinishSession(_ context.Context, id string, to contract.SessionStatus, at time.Time) (bool, error) {
	if to == contract.SessionPending {
		return false, contract.Errorf(contract.CodeInvalidInput, "store: a session cannot be finished as pending")
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return false, err
	}
	s, ok := m.st.Sessions[id]
	if !ok {
		return false, ErrNotFound
	}
	if s.Status != contract.SessionPending {
		return false, nil
	}
	s.Status = to
	s.FinishedAt = &at
	m.st.Sessions[id] = s
	return true, m.save()
}

// CountPendingSessions implements Store.
func (m *Memory) CountPendingSessions(_ context.Context, now time.Time) (int, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	n := 0
	for _, s := range m.st.Sessions {
		if s.Status == contract.SessionPending && now.Before(s.ExpiresAt) {
			n++
		}
	}
	return n, nil
}

// PruneSessions implements Store.
func (m *Memory) PruneSessions(_ context.Context, before time.Time) (int, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return 0, err
	}
	n := 0
	for id, s := range m.st.Sessions {
		if s.ExpiresAt.Before(before) {
			delete(m.st.Sessions, id)
			n++
		}
	}
	if n == 0 {
		return 0, nil
	}
	return n, m.save()
}

// PutToken implements Store.
func (m *Memory) PutToken(_ context.Context, t contract.TokenMetadata) error {
	if err := t.Validate(); err != nil {
		return err
	}
	if err := checkMode(m.mode, "token", t.ID, t.Mode); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return err
	}
	if _, ok := m.st.Tokens[t.ID]; ok {
		return contract.Errorf(contract.CodeConflict, "store: token already exists")
	}
	for _, other := range m.st.Tokens {
		if other.AccountRefID == t.AccountRefID && other.Generation >= t.Generation {
			return contract.Errorf(contract.CodeConflict, "store: token generation must increase")
		}
	}
	m.st.Tokens[t.ID] = CloneToken(t)
	return m.save()
}

// GetToken implements Store.
func (m *Memory) GetToken(_ context.Context, id string) (contract.TokenMetadata, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	t, ok := m.st.Tokens[id]
	if !ok {
		return contract.TokenMetadata{}, ErrNotFound
	}
	return CloneToken(t), nil
}

// CurrentToken implements Store.
func (m *Memory) CurrentToken(_ context.Context, accountRefID string) (contract.TokenMetadata, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	var best contract.TokenMetadata
	for _, t := range m.st.Tokens {
		if t.AccountRefID == accountRefID && t.Generation > best.Generation {
			best = t
		}
	}
	if best.Generation == 0 {
		return contract.TokenMetadata{}, ErrNotFound
	}
	return CloneToken(best), nil
}

// ListTokens implements Store.
func (m *Memory) ListTokens(context.Context) ([]contract.TokenMetadata, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := make([]contract.TokenMetadata, 0, len(m.st.Tokens))
	for _, t := range m.st.Tokens {
		out = append(out, CloneToken(t))
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].AccountRefID != out[j].AccountRefID {
			return out[i].AccountRefID < out[j].AccountRefID
		}
		return out[i].Generation < out[j].Generation
	})
	return out, nil
}

// TransitionToken implements Store.
func (m *Memory) TransitionToken(_ context.Context, id string, from []contract.TokenStatus, tr TokenTransition) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return false, err
	}
	t, ok := m.st.Tokens[id]
	if !ok {
		return false, ErrNotFound
	}
	if !slices.Contains(from, t.Status) {
		return false, nil
	}
	at := tr.At
	t.Status = tr.To
	t.StatusChangedAt = &at
	t.StatusReason = tr.Reason
	if tr.BrokerRevocation != "" {
		t.BrokerRevocation = tr.BrokerRevocation
	}
	m.st.Tokens[id] = t
	return true, m.save()
}

// PutHandle implements Store.
func (m *Memory) PutHandle(_ context.Context, h contract.ScopedHandle) error {
	if err := h.Validate(); err != nil {
		return err
	}
	if err := checkMode(m.mode, "handle", h.ID, h.Mode); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return err
	}
	if _, ok := m.st.Handles[h.ID]; ok {
		return contract.Errorf(contract.CodeConflict, "store: handle already exists")
	}
	m.st.Handles[h.ID] = CloneHandle(h)
	return m.save()
}

// GetHandle implements Store.
func (m *Memory) GetHandle(_ context.Context, id string) (contract.ScopedHandle, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	h, ok := m.st.Handles[id]
	if !ok {
		return contract.ScopedHandle{}, ErrNotFound
	}
	return CloneHandle(h), nil
}

// ListHandles implements Store.
func (m *Memory) ListHandles(_ context.Context, accountRefID string) ([]contract.ScopedHandle, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := []contract.ScopedHandle{}
	for _, h := range m.st.Handles {
		if accountRefID == "" || h.AccountRefID == accountRefID {
			out = append(out, CloneHandle(h))
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if !out[i].CreatedAt.Equal(out[j].CreatedAt) {
			return out[i].CreatedAt.Before(out[j].CreatedAt)
		}
		return out[i].ID < out[j].ID
	})
	return out, nil
}

// RevokeHandle implements Store.
func (m *Memory) RevokeHandle(_ context.Context, id string, at time.Time, reason string) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return false, err
	}
	h, ok := m.st.Handles[id]
	if !ok {
		return false, ErrNotFound
	}
	if h.Status != contract.HandleActive {
		return false, nil
	}
	h.Status, h.RevokedAt, h.RevokedReason = contract.HandleRevoked, &at, reason
	m.st.Handles[id] = h
	return true, m.save()
}

// RevokeHandlesForAccount implements Store.
func (m *Memory) RevokeHandlesForAccount(_ context.Context, accountRefID string, at time.Time, reason string) (int, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return 0, err
	}
	n := 0
	for id, h := range m.st.Handles {
		if h.AccountRefID == accountRefID && h.Status == contract.HandleActive {
			when := at
			h.Status, h.RevokedAt, h.RevokedReason = contract.HandleRevoked, &when, reason
			m.st.Handles[id] = h
			n++
		}
	}
	if n == 0 {
		return 0, nil
	}
	return n, m.save()
}

// PutCapabilitySnapshot implements Store.
func (m *Memory) PutCapabilitySnapshot(_ context.Context, c contract.CapabilitySnapshot) error {
	if err := c.Validate(); err != nil {
		return err
	}
	if err := checkMode(m.mode, "capability snapshot", c.ID, c.Mode); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return err
	}
	m.st.Snapshots[c.ID] = CloneSnapshot(c)
	if m.st.SnapshotSeq == nil {
		m.st.SnapshotSeq = map[string]int64{}
	}
	if _, seen := m.st.SnapshotSeq[c.ID]; !seen {
		m.st.NextSnapshotSeq++
		m.st.SnapshotSeq[c.ID] = m.st.NextSnapshotSeq
	}
	// Keep only the most recent few per account.
	var mine []contract.CapabilitySnapshot
	for _, other := range m.st.Snapshots {
		if other.AccountRefID == c.AccountRefID {
			mine = append(mine, other)
		}
	}
	sort.Slice(mine, func(i, j int) bool { return m.st.newerSnapshot(mine[i], mine[j]) })
	for i := snapshotsKept; i < len(mine); i++ {
		delete(m.st.Snapshots, mine[i].ID)
		delete(m.st.SnapshotSeq, mine[i].ID)
	}
	return m.save()
}

// LatestCapabilitySnapshot implements Store.
func (m *Memory) LatestCapabilitySnapshot(_ context.Context, accountRefID string) (contract.CapabilitySnapshot, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	var best contract.CapabilitySnapshot
	found := false
	for _, c := range m.st.Snapshots {
		if c.AccountRefID != accountRefID {
			continue
		}
		if !found || m.st.newerSnapshot(c, best) {
			best, found = c, true
		}
	}
	if !found {
		return contract.CapabilitySnapshot{}, ErrNotFound
	}
	return CloneSnapshot(best), nil
}

// DeleteCapabilitySnapshots implements Store.
func (m *Memory) DeleteCapabilitySnapshots(_ context.Context, accountRefID string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return err
	}
	n := 0
	for id, c := range m.st.Snapshots {
		if c.AccountRefID == accountRefID {
			delete(m.st.Snapshots, id)
			delete(m.st.SnapshotSeq, id)
			n++
		}
	}
	if n == 0 {
		return nil
	}
	return m.save()
}

// PutStaticIPAttestation implements Store.
func (m *Memory) PutStaticIPAttestation(_ context.Context, accountRefID string, e contract.StaticIPEvidence) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return err
	}
	e.CheckedAt = cloneTime(e.CheckedAt)
	m.st.Attestations[accountRefID] = e
	return m.save()
}

// GetStaticIPAttestation implements Store.
func (m *Memory) GetStaticIPAttestation(_ context.Context, accountRefID string) (contract.StaticIPEvidence, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	e, ok := m.st.Attestations[accountRefID]
	if !ok {
		return contract.StaticIPEvidence{}, ErrNotFound
	}
	e.CheckedAt = cloneTime(e.CheckedAt)
	return e, nil
}

// AppendAudit implements Store.
func (m *Memory) AppendAudit(_ context.Context, e contract.AuditEvent) (contract.AuditEvent, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if err := m.check(); err != nil {
		return contract.AuditEvent{}, err
	}
	e = CloneAudit(e)
	e.SchemaVersion = contract.SchemaAuditEvent
	e.Seq = m.seq + 1
	if m.auditF != nil {
		line, err := json.Marshal(e)
		if err != nil {
			return contract.AuditEvent{}, contract.Wrap(contract.CodeInternal, err, "store: cannot encode audit event")
		}
		if _, err := m.auditF.Write(append(line, '\n')); err != nil {
			return contract.AuditEvent{}, contract.Wrap(contract.CodeInternal, err, "store: cannot append audit event")
		}
	}
	m.seq = e.Seq
	m.audit = append(m.audit, e)
	return CloneAudit(e), nil
}

// ListAudit implements Store.
func (m *Memory) ListAudit(_ context.Context, afterSeq int64, limit int) ([]contract.AuditEvent, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := []contract.AuditEvent{}
	for _, e := range m.audit {
		if e.Seq <= afterSeq {
			continue
		}
		if limit > 0 && len(out) >= limit {
			break
		}
		out = append(out, CloneAudit(e))
	}
	return out, nil
}
