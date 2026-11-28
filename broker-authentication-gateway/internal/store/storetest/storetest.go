// Package storetest is the conformance suite every store.Store must pass. The
// in-memory, file and PostgreSQL stores all run it, so they cannot drift
// apart.
package storetest

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
)

// Mode is the mode every record in the suite belongs to.
const Mode = contract.ModeFixture

var t0 = time.Date(2026, 11, 30, 4, 0, 0, 0, time.UTC)

func sum(s string) string {
	h := sha256.Sum256([]byte(s))
	return hex.EncodeToString(h[:])
}

// Account builds a valid account reference.
func Account(b contract.Broker, label string) contract.BrokerAccountRef {
	return contract.BrokerAccountRef{
		SchemaVersion: contract.SchemaBrokerAccountRef, ID: contract.AccountID(b, Mode, label),
		Broker: b, Mode: Mode, Label: label, CreatedAt: t0,
	}
}

// Session builds a valid pending login session.
func Session(id string, acct contract.BrokerAccountRef, created time.Time) contract.AuthSession {
	return contract.AuthSession{
		SchemaVersion: contract.SchemaAuthSession, ID: "ses_" + id, AccountRefID: acct.ID, Broker: acct.Broker, Mode: Mode,
		StateSHA256: sum("state-" + id), NonceSHA256: sum("nonce-" + id), RedirectURI: "http://127.0.0.1:8787/callback/" + string(acct.Broker),
		Status: contract.SessionPending, CreatedAt: created, ExpiresAt: created.Add(10 * time.Minute),
		FlowData: map[string]string{"k": "v-" + id},
	}
}

// Token builds valid active token metadata.
func Token(id string, acct contract.BrokerAccountRef, gen int) contract.TokenMetadata {
	exp := t0.Add(18 * time.Hour)
	return contract.TokenMetadata{
		SchemaVersion: contract.SchemaTokenMetadata, ID: "tok_" + id, AccountRefID: acct.ID, Broker: acct.Broker, Mode: Mode,
		Generation: gen, Scopes: []contract.Scope{contract.ScopeProfileRead, contract.ScopePortfolioRead},
		Status: contract.TokenActive, Source: contract.SourceRedirectCallback, IssuedAt: t0, IngestedAt: t0,
		ExpiresAt: &exp, ExpiryBasis: contract.ExpiryFromDocumentedPolicy,
	}
}

// Handle builds a valid active handle.
func Handle(id string, acct contract.BrokerAccountRef, created time.Time) contract.ScopedHandle {
	return contract.ScopedHandle{
		SchemaVersion: contract.SchemaScopedHandle, ID: "hnd_" + id, AccountRefID: acct.ID, Broker: acct.Broker, Mode: Mode,
		Consumer: "reader", Scopes: []contract.Scope{contract.ScopeProfileRead}, Status: contract.HandleActive, CreatedAt: created,
	}
}

// Snapshot builds a valid capability snapshot.
func Snapshot(id string, acct contract.BrokerAccountRef, observed time.Time) contract.CapabilitySnapshot {
	return contract.CapabilitySnapshot{
		SchemaVersion: contract.SchemaCapabilitySnapshot, ID: "cap_" + id, AccountRefID: acct.ID, Broker: acct.Broker, Mode: Mode,
		TokenID: "tok_x", ObservedAt: observed, IngestedAt: observed, StaleAfter: observed.Add(12 * time.Hour), Source: "fixture",
		Capabilities: []contract.Capability{
			{Name: "exchange.NSE", Status: contract.CapabilitySupported, Evidence: "broker_api:GET /profile"},
			{Name: "account.ddpi", Status: contract.CapabilityUnknown, Evidence: "broker_api:GET /profile", Detail: "field absent"},
		},
		StaticIP: contract.StaticIPEvidence{Requirement: "unknown", Configured: "unknown", EvidenceSource: "none"},
		Warnings: []string{"w-" + id},
	}
}

func notFound(t *testing.T, err error) {
	t.Helper()
	if !errors.Is(err, store.ErrNotFound) {
		t.Fatalf("got %v, want store.ErrNotFound", err)
	}
}

func conflict(t *testing.T, err error) {
	t.Helper()
	if !contract.IsCode(err, contract.CodeConflict) {
		t.Fatalf("got %v, want CONFLICT", err)
	}
}

func ok(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
}

// Run runs the suite. open must return a new, empty store for Mode each time.
func Run(t *testing.T, open func(t *testing.T) store.Store) {
	ctx := context.Background()
	up := Account(contract.BrokerUpstox, "main")
	zd := Account(contract.BrokerZerodha, "main")

	t.Run("accounts", func(t *testing.T) {
		s := open(t)
		_, err := s.GetAccount(ctx, up.ID)
		notFound(t, err)
		ok(t, s.PutAccount(ctx, up))
		ok(t, s.PutAccount(ctx, zd))
		// Registering again keeps the original creation time.
		again := up
		again.CreatedAt = t0.Add(time.Hour)
		ok(t, s.PutAccount(ctx, again))
		got, err := s.GetAccount(ctx, up.ID)
		ok(t, err)
		if !got.CreatedAt.Equal(t0) || got.Label != "main" || got.Broker != contract.BrokerUpstox {
			t.Fatalf("account = %+v", got)
		}
		list, err := s.ListAccounts(ctx)
		ok(t, err)
		if len(list) != 2 || list[0].ID > list[1].ID {
			t.Fatalf("list = %+v", list)
		}
		bad := up
		bad.ID = "acct_wrong"
		if err := s.PutAccount(ctx, bad); !contract.IsCode(err, contract.CodeInvalidInput) {
			t.Fatalf("invalid account accepted: %v", err)
		}
		ok(t, s.Ping(ctx))
		if s.Kind() == "" {
			t.Fatal("Kind is empty")
		}
	})

	t.Run("sessions are single use", func(t *testing.T) {
		s := open(t)
		a := Session("a", up, t0)
		ok(t, s.CreateSession(ctx, a))
		conflict(t, s.CreateSession(ctx, a))
		dupState := Session("b", up, t0)
		dupState.StateSHA256 = a.StateSHA256
		conflict(t, s.CreateSession(ctx, dupState))
		dupNonce := Session("c", up, t0)
		dupNonce.NonceSHA256 = a.NonceSHA256
		conflict(t, s.CreateSession(ctx, dupNonce))

		got, err := s.GetSessionByState(ctx, a.StateSHA256)
		ok(t, err)
		if got.ID != a.ID || got.FlowData["k"] != "v-a" || !got.ExpiresAt.Equal(a.ExpiresAt) || got.Status != contract.SessionPending {
			t.Fatalf("session = %+v", got)
		}
		got, err = s.GetSessionByNonce(ctx, a.NonceSHA256)
		ok(t, err)
		if got.ID != a.ID {
			t.Fatalf("by nonce = %+v", got)
		}
		_, err = s.GetSessionByState(ctx, sum("unknown"))
		notFound(t, err)
		_, err = s.GetSessionByNonce(ctx, a.StateSHA256) // a state is not a nonce
		notFound(t, err)

		if _, err := s.FinishSession(ctx, a.ID, contract.SessionPending, t0); !contract.IsCode(err, contract.CodeInvalidInput) {
			t.Fatalf("finishing as pending: %v", err)
		}
		_, err = s.FinishSession(ctx, "ses_missing", contract.SessionConsumed, t0)
		notFound(t, err)
		won, err := s.FinishSession(ctx, a.ID, contract.SessionConsumed, t0.Add(time.Minute))
		ok(t, err)
		if !won {
			t.Fatal("first finish did not win")
		}
		won, err = s.FinishSession(ctx, a.ID, contract.SessionFailed, t0.Add(2*time.Minute))
		ok(t, err)
		if won {
			t.Fatal("a finished session was finished again")
		}
		got, _ = s.GetSessionByState(ctx, a.StateSHA256)
		if got.Status != contract.SessionConsumed || got.FinishedAt == nil || !got.FinishedAt.Equal(t0.Add(time.Minute)) {
			t.Fatalf("session after finish = %+v", got)
		}
	})

	t.Run("concurrent finish has exactly one winner", func(t *testing.T) {
		s := open(t)
		a := Session("race", up, t0)
		ok(t, s.CreateSession(ctx, a))
		var wg sync.WaitGroup
		var mu sync.Mutex
		wins := 0
		for i := 0; i < 16; i++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				won, err := s.FinishSession(ctx, a.ID, contract.SessionConsumed, t0.Add(time.Second))
				if err != nil {
					t.Error(err)
				}
				if won {
					mu.Lock()
					wins++
					mu.Unlock()
				}
			}()
		}
		wg.Wait()
		if wins != 1 {
			t.Fatalf("%d callers won the session, want exactly 1", wins)
		}
	})

	t.Run("pending count and pruning", func(t *testing.T) {
		s := open(t)
		ok(t, s.CreateSession(ctx, Session("p1", up, t0)))
		ok(t, s.CreateSession(ctx, Session("p2", up, t0.Add(5*time.Minute))))
		done := Session("p3", up, t0)
		ok(t, s.CreateSession(ctx, done))
		_, err := s.FinishSession(ctx, done.ID, contract.SessionConsumed, t0)
		ok(t, err)
		for _, c := range []struct {
			at   time.Time
			want int
		}{{t0, 2}, {t0.Add(10 * time.Minute), 1}, {t0.Add(16 * time.Minute), 0}} {
			n, err := s.CountPendingSessions(ctx, c.at)
			ok(t, err)
			if n != c.want {
				t.Fatalf("pending at %s = %d, want %d", c.at.Format(time.TimeOnly), n, c.want)
			}
		}
		n, err := s.PruneSessions(ctx, t0.Add(12*time.Minute))
		ok(t, err)
		if n != 2 {
			t.Fatalf("pruned %d, want 2", n)
		}
		_, err = s.GetSessionByState(ctx, sum("state-p1"))
		notFound(t, err)
		if _, err := s.GetSessionByState(ctx, sum("state-p2")); err != nil {
			t.Fatalf("unexpired session was pruned: %v", err)
		}
		n, err = s.PruneSessions(ctx, t0)
		ok(t, err)
		if n != 0 {
			t.Fatalf("pruned %d on a second pass", n)
		}
	})

	t.Run("tokens and transitions", func(t *testing.T) {
		s := open(t)
		_, err := s.CurrentToken(ctx, up.ID)
		notFound(t, err)
		t1 := Token("one", up, 1)
		ok(t, s.PutToken(ctx, t1))
		conflict(t, s.PutToken(ctx, t1))
		conflict(t, s.PutToken(ctx, Token("same-gen", up, 1)))
		ok(t, s.PutToken(ctx, Token("two", up, 2)))
		conflict(t, s.PutToken(ctx, Token("older", up, 1)))
		ok(t, s.PutToken(ctx, Token("other", zd, 1)))

		cur, err := s.CurrentToken(ctx, up.ID)
		ok(t, err)
		if cur.ID != "tok_two" || cur.Generation != 2 || len(cur.Scopes) != 2 || cur.ExpiresAt == nil || !cur.ExpiresAt.Equal(*t1.ExpiresAt) {
			t.Fatalf("current = %+v", cur)
		}
		got, err := s.GetToken(ctx, "tok_one")
		ok(t, err)
		if got.Generation != 1 {
			t.Fatalf("token = %+v", got)
		}
		_, err = s.GetToken(ctx, "tok_missing")
		notFound(t, err)
		list, err := s.ListTokens(ctx)
		ok(t, err)
		if len(list) != 3 {
			t.Fatalf("listed %d tokens", len(list))
		}

		_, err = s.TransitionToken(ctx, "tok_missing", []contract.TokenStatus{contract.TokenActive}, store.TokenTransition{To: contract.TokenExpired, At: t0})
		notFound(t, err)
		changed, err := s.TransitionToken(ctx, "tok_two", []contract.TokenStatus{contract.TokenExpired}, store.TokenTransition{To: contract.TokenRevoked, At: t0})
		ok(t, err)
		if changed {
			t.Fatal("transition applied from a status the token was not in")
		}
		at := t0.Add(time.Hour)
		changed, err = s.TransitionToken(ctx, "tok_two", []contract.TokenStatus{contract.TokenActive, contract.TokenExpired},
			store.TokenTransition{To: contract.TokenRevoked, At: at, Reason: "user_requested", BrokerRevocation: "confirmed"})
		ok(t, err)
		if !changed {
			t.Fatal("transition was not applied")
		}
		got, _ = s.GetToken(ctx, "tok_two")
		if got.Status != contract.TokenRevoked || got.StatusReason != "user_requested" || got.BrokerRevocation != "confirmed" ||
			got.StatusChangedAt == nil || !got.StatusChangedAt.Equal(at) {
			t.Fatalf("token after transition = %+v", got)
		}
		// A later transition without a broker result keeps the recorded one.
		_, err = s.TransitionToken(ctx, "tok_two", []contract.TokenStatus{contract.TokenRevoked}, store.TokenTransition{To: contract.TokenRevoked, At: at, Reason: "again"})
		ok(t, err)
		got, _ = s.GetToken(ctx, "tok_two")
		if got.BrokerRevocation != "confirmed" {
			t.Fatalf("broker revocation result was lost: %+v", got)
		}
		bad := Token("bad", up, 3)
		bad.ExpiresAt = nil
		if err := s.PutToken(ctx, bad); !contract.IsCode(err, contract.CodeInvalidInput) {
			t.Fatalf("invalid token accepted: %v", err)
		}
	})

	t.Run("handles", func(t *testing.T) {
		s := open(t)
		h1 := Handle("one", up, t0)
		h2 := Handle("two", up, t0.Add(time.Second))
		h3 := Handle("three", zd, t0)
		for _, h := range []contract.ScopedHandle{h1, h2, h3} {
			ok(t, s.PutHandle(ctx, h))
		}
		conflict(t, s.PutHandle(ctx, h1))
		_, err := s.GetHandle(ctx, "hnd_missing")
		notFound(t, err)
		list, err := s.ListHandles(ctx, up.ID)
		ok(t, err)
		if len(list) != 2 || list[0].ID != h1.ID || list[1].ID != h2.ID {
			t.Fatalf("list = %+v", list)
		}
		all, err := s.ListHandles(ctx, "")
		ok(t, err)
		if len(all) != 3 {
			t.Fatalf("listed %d handles", len(all))
		}

		_, err = s.RevokeHandle(ctx, "hnd_missing", t0, "x")
		notFound(t, err)
		changed, err := s.RevokeHandle(ctx, h1.ID, t0.Add(time.Minute), "no_longer_needed")
		ok(t, err)
		if !changed {
			t.Fatal("revoke did not apply")
		}
		changed, err = s.RevokeHandle(ctx, h1.ID, t0.Add(2*time.Minute), "again")
		ok(t, err)
		if changed {
			t.Fatal("a revoked handle was revoked again")
		}
		got, _ := s.GetHandle(ctx, h1.ID)
		if got.Status != contract.HandleRevoked || got.RevokedReason != "no_longer_needed" || got.RevokedAt == nil || !got.RevokedAt.Equal(t0.Add(time.Minute)) {
			t.Fatalf("handle = %+v", got)
		}
		n, err := s.RevokeHandlesForAccount(ctx, up.ID, t0.Add(time.Hour), "account_revoked")
		ok(t, err)
		if n != 1 {
			t.Fatalf("revoked %d handles for the account, want 1 (the other was already revoked)", n)
		}
		other, _ := s.GetHandle(ctx, h3.ID)
		if other.Status != contract.HandleActive {
			t.Fatal("another account's handle was revoked")
		}
		n, err = s.RevokeHandlesForAccount(ctx, "acct_nobody", t0, "x")
		ok(t, err)
		if n != 0 {
			t.Fatalf("revoked %d handles for an unknown account", n)
		}
	})

	t.Run("capability snapshots", func(t *testing.T) {
		s := open(t)
		_, err := s.LatestCapabilitySnapshot(ctx, up.ID)
		notFound(t, err)
		for i := 0; i < 8; i++ {
			ok(t, s.PutCapabilitySnapshot(ctx, Snapshot(fmt.Sprintf("s%d", i), up, t0.Add(time.Duration(i)*time.Hour))))
		}
		ok(t, s.PutCapabilitySnapshot(ctx, Snapshot("z", zd, t0)))
		got, err := s.LatestCapabilitySnapshot(ctx, up.ID)
		ok(t, err)
		if got.ID != "cap_s7" || len(got.Capabilities) != 2 || got.Warnings[0] != "w-s7" || !got.StaleAfter.Equal(t0.Add(19*time.Hour)) {
			t.Fatalf("latest = %+v", got)
		}
		c, found := got.Lookup("account.ddpi")
		if !found || c.Status != contract.CapabilityUnknown || c.Detail != "field absent" {
			t.Fatalf("an unknown capability was not preserved as unknown: %+v", c)
		}
		// An older observation arriving late does not become the latest.
		ok(t, s.PutCapabilitySnapshot(ctx, Snapshot("late", up, t0.Add(-time.Hour))))
		got, _ = s.LatestCapabilitySnapshot(ctx, up.ID)
		if got.ID != "cap_s7" {
			t.Fatalf("latest after a late arrival = %s", got.ID)
		}
		// Two snapshots observed at the same instant: the one stored last is
		// the latest, whatever their IDs sort as. Then more of them than are
		// kept: the latest is still the one stored last.
		for _, id := range []string{"tie-m", "tie-z", "tie-a"} {
			ok(t, s.PutCapabilitySnapshot(ctx, Snapshot(id, up, t0.Add(100*time.Hour))))
			got, err := s.LatestCapabilitySnapshot(ctx, up.ID)
			ok(t, err)
			if got.ID != "cap_"+id {
				t.Fatalf("latest of same-instant snapshots = %s, want the one just stored (cap_%s)", got.ID, id)
			}
		}
		for i := 9; i >= 0; i-- {
			id := fmt.Sprintf("same-%d", i)
			ok(t, s.PutCapabilitySnapshot(ctx, Snapshot(id, up, t0.Add(100*time.Hour))))
			got, err := s.LatestCapabilitySnapshot(ctx, up.ID)
			ok(t, err)
			if got.ID != "cap_"+id {
				t.Fatalf("latest after trimming = %s, want cap_%s", got.ID, id)
			}
		}
		ok(t, s.DeleteCapabilitySnapshots(ctx, up.ID))
		_, err = s.LatestCapabilitySnapshot(ctx, up.ID)
		notFound(t, err)
		if _, err := s.LatestCapabilitySnapshot(ctx, zd.ID); err != nil {
			t.Fatalf("another account's snapshot was deleted: %v", err)
		}
		ok(t, s.DeleteCapabilitySnapshots(ctx, up.ID))
		dup := Snapshot("dup", up, t0)
		dup.Capabilities = append(dup.Capabilities, dup.Capabilities[0])
		if err := s.PutCapabilitySnapshot(ctx, dup); !contract.IsCode(err, contract.CodeInvalidInput) {
			t.Fatalf("invalid snapshot accepted: %v", err)
		}
	})

	t.Run("static-IP attestations", func(t *testing.T) {
		s := open(t)
		_, err := s.GetStaticIPAttestation(ctx, up.ID)
		notFound(t, err)
		at := t0
		ok(t, s.PutStaticIPAttestation(ctx, up.ID, contract.StaticIPEvidence{Requirement: "unknown", Configured: "no", EvidenceSource: "user_attestation", CheckedAt: &at}))
		ok(t, s.PutStaticIPAttestation(ctx, up.ID, contract.StaticIPEvidence{Requirement: "unknown", Configured: "yes", EvidenceSource: "user_attestation", PrimaryMasked: "198.51.x.x", CheckedAt: &at, Reference: "console"}))
		got, err := s.GetStaticIPAttestation(ctx, up.ID)
		ok(t, err)
		if got.Configured != "yes" || got.PrimaryMasked != "198.51.x.x" || got.CheckedAt == nil || !got.CheckedAt.Equal(at) || got.Reference != "console" {
			t.Fatalf("attestation = %+v", got)
		}
	})

	t.Run("records of another mode are refused", func(t *testing.T) {
		s := open(t)
		other := contract.ModeLiveReadOnly
		if other == Mode {
			t.Fatal("the suite must not run in live_read_only")
		}
		mismatch := func(what string, err error) {
			t.Helper()
			if !contract.IsCode(err, contract.CodeModeMismatch) {
				t.Fatalf("%s for another mode: got %v, want MODE_MISMATCH", what, err)
			}
		}
		a := Account(contract.BrokerUpstox, "main")
		a.Mode = other
		a.ID = contract.AccountID(a.Broker, other, a.Label)
		mismatch("account", s.PutAccount(ctx, a))
		ses := Session("m", up, t0)
		ses.Mode = other
		mismatch("session", s.CreateSession(ctx, ses))
		tok := Token("m", up, 1)
		tok.Mode = other
		mismatch("token", s.PutToken(ctx, tok))
		h := Handle("m", up, t0)
		h.Mode = other
		mismatch("handle", s.PutHandle(ctx, h))
		c := Snapshot("m", up, t0)
		c.Mode = other
		mismatch("capability snapshot", s.PutCapabilitySnapshot(ctx, c))
		list, err := s.ListAccounts(ctx)
		ok(t, err)
		if len(list) != 0 {
			t.Fatalf("a refused record was stored: %+v", list)
		}
	})

	t.Run("audit trail", func(t *testing.T) {
		s := open(t)
		var seqs []int64
		for i := 0; i < 5; i++ {
			e, err := s.AppendAudit(ctx, contract.AuditEvent{
				At: t0.Add(time.Duration(i) * time.Second), CorrelationID: "cid_0011223344556677", Action: "access.deny", Outcome: "denied",
				ErrorCode: contract.CodeAuthExpired, Broker: contract.BrokerUpstox, Mode: Mode, AccountRefID: up.ID,
				Detail: map[string]string{"n": fmt.Sprint(i)},
			})
			ok(t, err)
			if e.SchemaVersion != contract.SchemaAuditEvent {
				t.Fatalf("schema = %q", e.SchemaVersion)
			}
			seqs = append(seqs, e.Seq)
		}
		for i := 1; i < len(seqs); i++ {
			if seqs[i] <= seqs[i-1] {
				t.Fatalf("sequence numbers are not increasing: %v", seqs)
			}
		}
		all, err := s.ListAudit(ctx, 0, 0)
		ok(t, err)
		if len(all) != 5 || all[0].Seq != seqs[0] || all[4].Detail["n"] != "4" || all[2].ErrorCode != contract.CodeAuthExpired || !all[1].At.Equal(t0.Add(time.Second)) {
			t.Fatalf("audit = %+v", all)
		}
		tail, err := s.ListAudit(ctx, seqs[2], 0)
		ok(t, err)
		if len(tail) != 2 || tail[0].Seq != seqs[3] {
			t.Fatalf("tail = %+v", tail)
		}
		page, err := s.ListAudit(ctx, 0, 2)
		ok(t, err)
		if len(page) != 2 || page[1].Seq != seqs[1] {
			t.Fatalf("page = %+v", page)
		}
	})
}

// RunPersistence checks that a store reopened on the same backing storage
// still has everything, as after a restart. reopen closes nothing itself: it
// is given the old store and returns the new one.
func RunPersistence(t *testing.T, open func(t *testing.T) store.Store, reopen func(t *testing.T, old store.Store) store.Store) {
	ctx := context.Background()
	up := Account(contract.BrokerUpstox, "main")
	s := open(t)
	ok(t, s.PutAccount(ctx, up))
	ses := Session("keep", up, t0)
	ok(t, s.CreateSession(ctx, ses))
	_, err := s.FinishSession(ctx, ses.ID, contract.SessionConsumed, t0)
	ok(t, err)
	ok(t, s.PutToken(ctx, Token("keep", up, 1)))
	_, err = s.TransitionToken(ctx, "tok_keep", []contract.TokenStatus{contract.TokenActive}, store.TokenTransition{To: contract.TokenRevoked, At: t0, Reason: "r"})
	ok(t, err)
	h := Handle("keep", up, t0)
	ok(t, s.PutHandle(ctx, h))
	_, err = s.RevokeHandle(ctx, h.ID, t0, "r")
	ok(t, err)
	ok(t, s.PutCapabilitySnapshot(ctx, Snapshot("keep", up, t0)))
	first, err := s.AppendAudit(ctx, contract.AuditEvent{At: t0, Action: "a", Outcome: "ok", Mode: Mode})
	ok(t, err)

	s = reopen(t, s)
	if _, err := s.GetAccount(ctx, up.ID); err != nil {
		t.Fatalf("account lost: %v", err)
	}
	got, err := s.GetSessionByState(ctx, ses.StateSHA256)
	if err != nil || got.Status != contract.SessionConsumed {
		t.Fatalf("session after restart = %+v, %v; a consumed login must stay consumed", got, err)
	}
	tok, err := s.CurrentToken(ctx, up.ID)
	if err != nil || tok.Status != contract.TokenRevoked {
		t.Fatalf("token after restart = %+v, %v", tok, err)
	}
	hh, err := s.GetHandle(ctx, h.ID)
	if err != nil || hh.Status != contract.HandleRevoked {
		t.Fatalf("handle after restart = %+v, %v; a revoked handle must stay revoked", hh, err)
	}
	if _, err := s.LatestCapabilitySnapshot(ctx, up.ID); err != nil {
		t.Fatalf("snapshot lost: %v", err)
	}
	next, err := s.AppendAudit(ctx, contract.AuditEvent{At: t0, Action: "b", Outcome: "ok", Mode: Mode})
	ok(t, err)
	if next.Seq <= first.Seq {
		t.Fatalf("audit sequence restarted: %d after %d", next.Seq, first.Seq)
	}
	evs, err := s.ListAudit(ctx, 0, 0)
	ok(t, err)
	if len(evs) != 2 || evs[0].Action != "a" || evs[1].Action != "b" {
		t.Fatalf("audit after restart = %+v", evs)
	}
}
