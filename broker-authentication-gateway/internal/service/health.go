package service

import (
	"context"
	"errors"
	"io"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
)

// Authorization states reported by health.
const (
	AuthStateAuthorized     = "authorized"
	AuthStateReauthRequired = "reauthorization_required"
	AuthStateRevoked        = "revoked"
	AuthStateNotAuthorized  = "not_authorized"
)

// Health reports component and per-account status. It carries opaque
// references and timings only: no broker identifiers, no token material.
//
// An account that needs reauthorization is a normal daily condition, so it
// does not degrade the gateway's own status.
func (s *Service) Health(ctx context.Context) contract.HealthReport {
	now := s.now()
	rep := contract.HealthReport{
		SchemaVersion: contract.SchemaHealthReport,
		Status:        "ok",
		Mode:          s.mode,
		At:            now,
		Components:    map[string]string{},
		Accounts:      []contract.AccountHealth{},
	}
	degrade := func(component string, err error) {
		rep.Status = "degraded"
		rep.Components[component] = "error: " + string(contract.CodeOf(err))
	}

	rep.Components["store"] = "ok (" + s.store.Kind() + ")"
	if err := s.store.Ping(ctx); err != nil {
		degrade("store", err)
	}
	rep.Components["vault"] = "ok (" + s.vault.Kind() + ")"
	if _, err := s.vault.Len(ctx); err != nil {
		degrade("vault", err)
	}
	if s.metrics.Counter("authgw_audit_write_failures_total") > 0 {
		rep.Status = "degraded"
		rep.Components["audit"] = "error: audit writes have failed since start"
	} else {
		rep.Components["audit"] = "ok"
	}

	if n, err := s.store.CountPendingSessions(ctx, now); err == nil {
		rep.PendingSessions = n
	}
	accts, err := s.store.ListAccounts(ctx)
	if err != nil {
		degrade("store", err)
		return rep
	}
	for _, a := range accts {
		ah := contract.AccountHealth{AccountRefID: a.ID, Broker: a.Broker, AuthState: AuthStateNotAuthorized}
		tok, err := s.store.CurrentToken(ctx, a.ID)
		switch {
		case err == nil:
			ah.ExpiresAt, ah.ExpiryBasis = tok.ExpiresAt, tok.ExpiryBasis
			switch {
			case tok.Status == contract.TokenRevoked:
				ah.AuthState = AuthStateRevoked
			case tok.UsableAt(now, s.opts.ExpirySkew) == nil:
				ah.AuthState = AuthStateAuthorized
				if tok.ExpiresAt != nil {
					secs := int64(tok.ExpiresAt.Sub(now).Seconds())
					ah.SecondsToExpiry = &secs
				}
			default:
				ah.AuthState = AuthStateReauthRequired
			}
		case !errors.Is(err, store.ErrNotFound):
			degrade("store", err)
		}
		if hs, err := s.store.ListHandles(ctx, a.ID); err == nil {
			for _, h := range hs {
				if h.Status == contract.HandleActive && (h.ExpiresAt == nil || now.Before(*h.ExpiresAt)) {
					ah.ActiveHandles++
				}
			}
		}
		if snap, err := s.store.LatestCapabilitySnapshot(ctx, a.ID); err == nil {
			age := int64(now.Sub(snap.ObservedAt).Seconds())
			ah.CapabilityAgeSeconds = &age
			ah.CapabilityStale = !now.Before(snap.StaleAfter) || snap.TokenID != tok.ID
		}
		rep.Accounts = append(rep.Accounts, ah)
	}
	if s.mode.Offline() {
		rep.Notes = append(rep.Notes, "Offline mode: every broker is the built-in synthetic fixture. Nothing here reflects a real account.")
	}
	return rep
}

// WriteMetrics writes Prometheus text, including gauges computed from current
// state. Labels are limited to broker, mode and state; nothing identifies an
// account.
func (s *Service) WriteMetrics(ctx context.Context, w io.Writer) {
	rep := s.Health(ctx)
	up := 1.0
	if rep.Status != "ok" {
		up = 0
	}
	states := []string{AuthStateAuthorized, AuthStateReauthRequired, AuthStateRevoked, AuthStateNotAuthorized}
	type bs struct {
		b  contract.Broker
		st string
	}
	accounts := map[bs]float64{}
	handles := map[contract.Broker]float64{}
	for _, a := range rep.Accounts {
		accounts[bs{a.Broker, a.AuthState}]++
		handles[a.Broker] += float64(a.ActiveHandles)
	}
	gauges := []Gauge{
		{Name: "authgw_up", Value: up, Labels: []string{"mode", string(s.mode)}},
		{Name: "authgw_pending_sessions", Value: float64(rep.PendingSessions)},
	}
	for _, b := range s.Brokers() {
		for _, st := range states {
			gauges = append(gauges, Gauge{Name: "authgw_accounts", Value: accounts[bs{b, st}], Labels: []string{"broker", string(b), "auth_state", st}})
		}
		gauges = append(gauges, Gauge{Name: "authgw_active_handles", Value: handles[b], Labels: []string{"broker", string(b)}})
	}
	s.metrics.WritePrometheus(w, gauges)
}
