package service

import (
	"context"
	"errors"
	"slices"
	"strconv"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
)

// GrantHandle issues a scoped handle for a consumer. Scopes are capped by what
// the broker and mode allow, so a write scope can never be granted in
// live_read_only. A ttl of zero means the handle has no expiry of its own; it
// is still bounded by the token's.
func (s *Service) GrantHandle(ctx context.Context, accountID, consumer string, scopes []contract.Scope, ttl time.Duration) (contract.ScopedHandle, error) {
	ctx = s.ensureCID(ctx)
	ev := contract.AuditEvent{AccountRefID: accountID, Detail: map[string]string{"consumer": consumer, "scopes": scopeList(scopes)}}
	acct, err := s.Account(ctx, accountID)
	if err != nil {
		return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, err)
	}
	ev.Broker = acct.Broker
	conn, err := s.connector(acct.Broker)
	if err != nil {
		return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, err)
	}
	if !contract.ValidConsumer(consumer) {
		return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, contract.Errorf(contract.CodeInvalidInput, "invalid consumer name"))
	}
	if len(scopes) == 0 || ttl < 0 {
		return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, contract.Errorf(contract.CodeInvalidInput, "at least one scope and a non-negative ttl are required"))
	}
	scopes = slices.Clone(scopes)
	slices.Sort(scopes)
	scopes = slices.Compact(scopes)
	for _, sc := range scopes {
		if !sc.Valid() {
			return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, contract.Errorf(contract.CodeInvalidInput, "unknown scope %q", sc))
		}
		if !sc.AllowedIn(s.mode) {
			return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, contract.Errorf(contract.CodeWriteBlocked, "scope %s is never available in %s mode", sc, s.mode))
		}
		if !slices.Contains(conn.Scopes(), sc) {
			return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, contract.Errorf(contract.CodeScopeDenied, "scope %s is not available for %s in %s mode", sc, acct.Broker, s.mode))
		}
	}
	id, err := s.newID("hnd_")
	if err != nil {
		return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, err)
	}
	now := s.now()
	h := contract.ScopedHandle{
		SchemaVersion: contract.SchemaScopedHandle,
		ID:            id,
		AccountRefID:  acct.ID,
		Broker:        acct.Broker,
		Mode:          s.mode,
		Consumer:      consumer,
		Scopes:        scopes,
		Status:        contract.HandleActive,
		CreatedAt:     now,
	}
	if ttl > 0 {
		exp := now.Add(ttl)
		h.ExpiresAt = &exp
	}
	if err := s.store.PutHandle(ctx, h); err != nil {
		return contract.ScopedHandle{}, s.fail(ctx, "handle.grant", ev, err)
	}
	ev.Action, ev.HandleID = "handle.grant", id
	s.audit(ctx, ev)
	return h, nil
}

// Handles lists the handles for an account.
func (s *Service) Handles(ctx context.Context, accountID string) ([]contract.ScopedHandle, error) {
	return s.store.ListHandles(ctx, accountID)
}

// RevokeHandle ends one consumer's access without touching the token.
func (s *Service) RevokeHandle(ctx context.Context, handleID, reason string) error {
	ctx = s.ensureCID(ctx)
	h, err := s.store.GetHandle(ctx, handleID)
	if err != nil {
		return notFound(err, "handle")
	}
	changed, err := s.store.RevokeHandle(ctx, handleID, s.now(), reason)
	if err != nil {
		return err
	}
	if changed {
		s.audit(ctx, contract.AuditEvent{Action: "handle.revoke", Broker: h.Broker, AccountRefID: h.AccountRefID, HandleID: handleID,
			Detail: map[string]string{"reason": reason, "consumer": h.Consumer}})
	}
	return nil
}

// Token returns the current token metadata for an account, applying expiry.
func (s *Service) Token(ctx context.Context, accountID string) (contract.TokenMetadata, error) {
	tok, err := s.store.CurrentToken(ctx, accountID)
	if err != nil {
		return contract.TokenMetadata{}, notFound(err, "token")
	}
	return tok, nil
}

// Broker-side revocation outcomes.
const (
	BrokerRevocationConfirmed    = "confirmed"
	BrokerRevocationFailed       = "failed"
	BrokerRevocationUnsupported  = "unsupported"
	BrokerRevocationNotAttempted = "not_attempted"
)

// RevokeResult reports exactly what a revocation did and did not achieve.
type RevokeResult struct {
	AccountRefID   string `json:"account_ref_id"`
	TokenID        string `json:"token_id,omitempty"`
	HandlesRevoked int    `json:"handles_revoked"`
	SecretPurged   bool   `json:"secret_purged"`
	// BrokerRevocation is "confirmed", "failed", "unsupported" or
	// "not_attempted". Anything but "confirmed" means the token may remain
	// valid at the broker until it expires, although the gateway no longer
	// holds it.
	BrokerRevocation string `json:"broker_revocation"`
	Note             string `json:"note,omitempty"`
}

// Revoke ends all access to an account. It fails closed: the token and every
// dependent handle are disabled locally before the broker is contacted, and
// the secret is purged whether or not the broker confirms.
//
// Handles revoked here stay revoked. After the user reauthorizes, access has
// to be granted again.
func (s *Service) Revoke(ctx context.Context, accountID, reason string) (RevokeResult, error) {
	ctx = s.ensureCID(ctx)
	res := RevokeResult{AccountRefID: accountID, BrokerRevocation: BrokerRevocationNotAttempted}
	ev := contract.AuditEvent{AccountRefID: accountID}
	acct, err := s.Account(ctx, accountID)
	if err != nil {
		return res, s.fail(ctx, "account.revoke", ev, err)
	}
	ev.Broker = acct.Broker
	conn, err := s.connector(acct.Broker)
	if err != nil {
		return res, s.fail(ctx, "account.revoke", ev, err)
	}
	if reason == "" {
		reason = "user_requested"
	}

	unlock := s.lockAccount(acct.ID)
	defer unlock()
	now := s.now()

	tok, err := s.store.CurrentToken(ctx, acct.ID)
	haveToken := err == nil
	if err != nil && !errors.Is(err, store.ErrNotFound) {
		return res, s.fail(ctx, "account.revoke", ev, err)
	}
	wasLive := false
	if haveToken {
		res.TokenID, ev.TokenID = tok.ID, tok.ID
		wasLive = tok.Status == contract.TokenActive && tok.ExpiresAt != nil && now.Before(*tok.ExpiresAt)
		if _, err := s.store.TransitionToken(ctx, tok.ID,
			[]contract.TokenStatus{contract.TokenActive, contract.TokenExpired},
			store.TokenTransition{To: contract.TokenRevoked, At: now, Reason: reason}); err != nil {
			return res, s.fail(ctx, "account.revoke", ev, err)
		}
	}
	n, err := s.store.RevokeHandlesForAccount(ctx, acct.ID, now, reason)
	if err != nil {
		return res, s.fail(ctx, "account.revoke", ev, err)
	}
	res.HandlesRevoked = n

	if haveToken {
		// Local access is now off. Tell the broker, best effort, then purge.
		if cred, err := s.loadCredential(ctx, tok.ID); err == nil && wasLive {
			rctx, cancel := context.WithTimeout(ctx, 15*time.Second)
			err := conn.Revoke(rctx, cred)
			cancel()
			switch {
			case err == nil:
				res.BrokerRevocation = BrokerRevocationConfirmed
			case contract.IsCode(err, contract.CodeUnsupportedCapability):
				res.BrokerRevocation = BrokerRevocationUnsupported
				res.Note = "The broker has no revocation call. The token may stay valid there until it expires; revoke it on the broker's site to end it sooner."
			default:
				res.BrokerRevocation = BrokerRevocationFailed
				res.Note = "The broker did not confirm revocation. The token may stay valid there until it expires; revoke it on the broker's site."
			}
		}
		if res.BrokerRevocation == BrokerRevocationNotAttempted {
			res.Note = "The token had already expired or been ended by the gateway's record, so the broker was not contacted."
		}
		if err := s.vault.Delete(ctx, tok.ID); err != nil {
			return res, s.fail(ctx, "account.revoke", ev, err)
		}
		res.SecretPurged = true
		if _, err := s.store.TransitionToken(ctx, tok.ID, []contract.TokenStatus{contract.TokenRevoked},
			store.TokenTransition{To: contract.TokenRevoked, At: now, Reason: reason, BrokerRevocation: res.BrokerRevocation}); err != nil {
			return res, s.fail(ctx, "account.revoke", ev, err)
		}
	}
	if err := s.store.DeleteCapabilitySnapshots(ctx, acct.ID); err != nil {
		return res, s.fail(ctx, "account.revoke", ev, err)
	}

	s.metrics.Inc("authgw_revocations_total", "broker", string(acct.Broker), "broker_revocation", res.BrokerRevocation)
	ev.Action = "account.revoke"
	ev.Detail = map[string]string{
		"reason": reason, "handles_revoked": strconv.Itoa(n),
		"broker_revocation": res.BrokerRevocation, "secret_purged": strconv.FormatBool(res.SecretPurged),
	}
	s.audit(ctx, ev)
	return res, nil
}

// SweepResult counts what a sweep changed.
type SweepResult struct {
	TokensExpired  int `json:"tokens_expired"`
	SessionsPruned int `json:"sessions_pruned"`
}

// Sweep expires tokens whose time has passed, purging their secrets, and
// prunes old login sessions. Access checks enforce expiry on their own; the
// sweep makes sure an idle gateway does not keep a dead secret on disk.
func (s *Service) Sweep(ctx context.Context) (SweepResult, error) {
	ctx = s.ensureCID(ctx)
	var res SweepResult
	toks, err := s.store.ListTokens(ctx)
	if err != nil {
		return res, err
	}
	now := s.now()
	for _, tok := range toks {
		if tok.Status != contract.TokenActive || tok.ExpiresAt == nil || now.Add(s.opts.ExpirySkew).Before(*tok.ExpiresAt) {
			continue
		}
		unlock := s.lockAccount(tok.AccountRefID)
		s.expireToken(ctx, tok, "expired")
		unlock()
		res.TokensExpired++
	}
	res.SessionsPruned, err = s.store.PruneSessions(ctx, now.Add(-24*time.Hour))
	return res, err
}
