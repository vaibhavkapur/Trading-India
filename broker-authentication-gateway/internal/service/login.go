package service

import (
	"context"
	"errors"
	"net/url"
	"strconv"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/broker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
)

// maxDeclaredExpiry caps a user-declared expiry. The longest documented token
// lifetime among the supported brokers is Upstox's 30-day sandbox token.
const maxDeclaredExpiry = 31 * 24 * time.Hour

// RegisterAccount creates (or returns) the reference for one of the user's
// accounts. The label is a local alias; it must not be the broker client ID.
func (s *Service) RegisterAccount(ctx context.Context, b contract.Broker, label string) (contract.BrokerAccountRef, error) {
	ctx = s.ensureCID(ctx)
	if _, err := s.connector(b); err != nil {
		return contract.BrokerAccountRef{}, err
	}
	a := contract.BrokerAccountRef{
		SchemaVersion: contract.SchemaBrokerAccountRef,
		ID:            contract.AccountID(b, s.mode, label),
		Broker:        b,
		Mode:          s.mode,
		Label:         label,
		CreatedAt:     s.now(),
	}
	if err := a.Validate(); err != nil {
		return contract.BrokerAccountRef{}, err
	}
	if existing, err := s.store.GetAccount(ctx, a.ID); err == nil {
		return existing, nil
	} else if !errors.Is(err, store.ErrNotFound) {
		return contract.BrokerAccountRef{}, err
	}
	if err := s.store.PutAccount(ctx, a); err != nil {
		return contract.BrokerAccountRef{}, err
	}
	s.audit(ctx, contract.AuditEvent{Action: "account.register", Broker: b, AccountRefID: a.ID})
	return a, nil
}

// Account returns an account reference.
func (s *Service) Account(ctx context.Context, id string) (contract.BrokerAccountRef, error) {
	a, err := s.store.GetAccount(ctx, id)
	if err != nil {
		return contract.BrokerAccountRef{}, notFound(err, "account")
	}
	if a.Mode != s.mode {
		return contract.BrokerAccountRef{}, contract.Errorf(contract.CodeModeMismatch, "account belongs to mode %q, gateway is %q", a.Mode, s.mode)
	}
	return a, nil
}

// Accounts lists account references.
func (s *Service) Accounts(ctx context.Context) ([]contract.BrokerAccountRef, error) {
	return s.store.ListAccounts(ctx)
}

// LoginTicket is what the HTTP layer needs to send the user to the broker.
type LoginTicket struct {
	SessionID string
	Broker    contract.Broker
	// AuthURL is where to send the user's browser. It carries the state
	// value, so it is wrapped to keep it out of logs.
	AuthURL redact.Secret
	// Nonce must be set as an HttpOnly cookie on the user's browser and
	// presented again at the callback.
	Nonce     redact.Secret
	ExpiresAt time.Time
}

// RedirectURI is the callback URL registered with a broker.
func (s *Service) RedirectURI(b contract.Broker) string {
	return s.opts.CallbackBaseURL + "/callback/" + string(b)
}

// StartLogin begins a user-driven redirect login. The user completes it in
// their own browser on the broker's site; the gateway never sees a password or
// an OTP.
func (s *Service) StartLogin(ctx context.Context, accountID string) (LoginTicket, error) {
	ctx = s.ensureCID(ctx)
	ev := contract.AuditEvent{AccountRefID: accountID}
	acct, err := s.Account(ctx, accountID)
	if err != nil {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, err)
	}
	ev.Broker = acct.Broker
	conn, err := s.connector(acct.Broker)
	if err != nil {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, err)
	}
	if s.opts.CallbackBaseURL == "" {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, contract.Errorf(contract.CodeConfigInvalid, "callback base URL is not configured"))
	}
	now := s.now()
	pending, err := s.store.CountPendingSessions(ctx, now)
	if err != nil {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, err)
	}
	if pending >= s.opts.MaxPendingSessions {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, contract.Errorf(contract.CodeTooManySessions, "too many logins in progress; finish or wait for them to expire"))
	}

	state, err := s.newSecretValue()
	if err != nil {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, err)
	}
	nonce, err := s.newSecretValue()
	if err != nil {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, err)
	}
	s.red.Add(state, nonce)
	id, err := s.newID("ses_")
	if err != nil {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, err)
	}

	redirect := s.RedirectURI(acct.Broker)
	start, err := conn.StartLogin(ctx, broker.StartRequest{State: state, RedirectURI: redirect})
	if err != nil {
		s.metrics.Inc("authgw_logins_total", "broker", string(acct.Broker), "stage", "start", "outcome", string(contract.CodeOf(err)))
		return LoginTicket{}, s.fail(ctx, "login.start", ev, err)
	}
	ses := contract.AuthSession{
		SchemaVersion: contract.SchemaAuthSession,
		ID:            id,
		AccountRefID:  acct.ID,
		Broker:        acct.Broker,
		Mode:          s.mode,
		StateSHA256:   sha256Hex(state),
		NonceSHA256:   sha256Hex(nonce),
		RedirectURI:   redirect,
		Status:        contract.SessionPending,
		CreatedAt:     now,
		ExpiresAt:     now.Add(s.opts.SessionTTL),
		FlowData:      start.FlowData,
	}
	if err := s.store.CreateSession(ctx, ses); err != nil {
		return LoginTicket{}, s.fail(ctx, "login.start", ev, err)
	}
	s.metrics.Inc("authgw_logins_total", "broker", string(acct.Broker), "stage", "start", "outcome", "ok")
	ev.Action, ev.Detail = "login.start", map[string]string{"session_id": id, "flow": string(contract.SourceRedirectCallback)}
	s.audit(ctx, ev)
	return LoginTicket{SessionID: id, Broker: acct.Broker, AuthURL: redact.NewSecret(start.AuthURL), Nonce: redact.NewSecret(nonce), ExpiresAt: ses.ExpiresAt}, nil
}

// CompleteLogin validates a broker callback and, if it is genuine, exchanges
// the code and takes custody of the token.
//
// A callback is accepted only if it maps to a pending, unexpired session for
// the same broker and mode, carries the nonce cookie set when that session
// started, and has not been used before. The raw query is never logged.
func (s *Service) CompleteLogin(ctx context.Context, b contract.Broker, q url.Values, nonce string) (contract.TokenMetadata, error) {
	ctx = s.ensureCID(ctx)
	tok, ev, err := s.completeLogin(ctx, b, q, nonce)
	outcome := "ok"
	if err != nil {
		outcome = string(contract.CodeOf(err))
	}
	s.metrics.Inc("authgw_logins_total", "broker", string(b), "stage", "callback", "outcome", outcome)
	if err != nil {
		return contract.TokenMetadata{}, s.fail(ctx, "login.callback", ev, err)
	}
	return tok, nil
}

func (s *Service) completeLogin(ctx context.Context, b contract.Broker, q url.Values, nonce string) (contract.TokenMetadata, contract.AuditEvent, error) {
	ev := contract.AuditEvent{Broker: b}
	conn, err := s.connector(b)
	if err != nil {
		return contract.TokenMetadata{}, ev, err
	}
	cb, parseErr := conn.ParseCallback(q)
	if contract.IsCode(parseErr, contract.CodeUnsupportedCapability) {
		return contract.TokenMetadata{}, ev, parseErr
	}
	s.red.AddSecret(cb.Code)

	invalid := contract.Errorf(contract.CodeInvalidState, "callback does not match a login started by this gateway")
	var ses contract.AuthSession
	switch conn.Binding() {
	case broker.BindQueryState, broker.BindRedirectParams:
		if cb.State == "" {
			return contract.TokenMetadata{}, ev, invalid
		}
		ses, err = s.store.GetSessionByState(ctx, sha256Hex(cb.State))
	case broker.BindNonceCookie:
		if nonce == "" {
			return contract.TokenMetadata{}, ev, invalid
		}
		ses, err = s.store.GetSessionByNonce(ctx, sha256Hex(nonce))
	default:
		return contract.TokenMetadata{}, ev, contract.Errorf(contract.CodeUnsupportedCapability, "%s has no redirect login", b)
	}
	if errors.Is(err, store.ErrNotFound) {
		return contract.TokenMetadata{}, ev, invalid
	}
	if err != nil {
		return contract.TokenMetadata{}, ev, err
	}
	// A state minted for one broker or mode must not complete another's login.
	if ses.Broker != b || ses.Mode != s.mode {
		return contract.TokenMetadata{}, ev, invalid
	}
	ev.AccountRefID = ses.AccountRefID
	ev.Detail = map[string]string{"session_id": ses.ID}

	// The nonce cookie ties the callback to the browser that started the
	// login. A mismatch leaves the session untouched so that someone replaying
	// a captured callback URL cannot burn the real user's login.
	if !constEq(sha256Hex(nonce), ses.NonceSHA256) {
		return contract.TokenMetadata{}, ev, contract.Errorf(contract.CodeNonceMismatch, "callback did not come from the browser that started this login")
	}
	now := s.now()
	switch ses.Status {
	case contract.SessionPending:
	case contract.SessionExpired:
		return contract.TokenMetadata{}, ev, contract.Errorf(contract.CodeSessionExpired, "login attempt expired; start again")
	default:
		return contract.TokenMetadata{}, ev, contract.Errorf(contract.CodeSessionReplayed, "this login callback was already used")
	}
	if !now.Before(ses.ExpiresAt) {
		_, _ = s.store.FinishSession(ctx, ses.ID, contract.SessionExpired, now)
		return contract.TokenMetadata{}, ev, contract.Errorf(contract.CodeSessionExpired, "login attempt expired; start again")
	}
	if parseErr != nil {
		return contract.TokenMetadata{}, ev, parseErr
	}

	// Single use: whoever wins this compare-and-set owns the callback.
	final := contract.SessionConsumed
	if cb.Denied {
		final = contract.SessionFailed
	}
	won, err := s.store.FinishSession(ctx, ses.ID, final, now)
	if err != nil {
		return contract.TokenMetadata{}, ev, err
	}
	if !won {
		return contract.TokenMetadata{}, ev, contract.Errorf(contract.CodeSessionReplayed, "this login callback was already used")
	}
	if cb.Denied {
		return contract.TokenMetadata{}, ev, contract.Errorf(contract.CodeCallbackDenied, "the broker reported that access was not granted")
	}

	acct, err := s.Account(ctx, ses.AccountRefID)
	if err != nil {
		return contract.TokenMetadata{}, ev, err
	}
	// The exchange is sent exactly once. The code is single use, so an
	// ambiguous failure is reported and the user starts again.
	grant, err := conn.Exchange(ctx, broker.ExchangeRequest{Code: cb.Code, RedirectURI: ses.RedirectURI, FlowData: ses.FlowData})
	if err != nil {
		if !contract.IsCode(err, contract.CodeTokenExchangeFailed) {
			err = contract.Wrap(contract.CodeTokenExchangeFailed, err, "token exchange with %s failed: %s", b, contract.CodeOf(err))
		}
		return contract.TokenMetadata{}, ev, err
	}
	tok, err := s.installToken(ctx, acct, conn, grant, contract.SourceRedirectCallback, nil)
	return tok, ev, err
}

// KeyLogin obtains a token for brokers whose flow is "approve the API key on
// the broker's site, then request a token" (Groww). It is only ever called on
// an explicit user action, never on a timer.
func (s *Service) KeyLogin(ctx context.Context, accountID string) (contract.TokenMetadata, error) {
	ctx = s.ensureCID(ctx)
	ev := contract.AuditEvent{AccountRefID: accountID}
	acct, err := s.Account(ctx, accountID)
	if err != nil {
		return contract.TokenMetadata{}, s.fail(ctx, "login.key_approval", ev, err)
	}
	ev.Broker = acct.Broker
	conn, err := s.connector(acct.Broker)
	if err != nil {
		return contract.TokenMetadata{}, s.fail(ctx, "login.key_approval", ev, err)
	}
	grant, err := conn.KeyLogin(ctx)
	if err != nil {
		s.metrics.Inc("authgw_logins_total", "broker", string(acct.Broker), "stage", "key_approval", "outcome", string(contract.CodeOf(err)))
		return contract.TokenMetadata{}, s.fail(ctx, "login.key_approval", ev, err)
	}
	tok, err := s.installToken(ctx, acct, conn, grant, contract.SourceKeyApproval, nil)
	if err != nil {
		return contract.TokenMetadata{}, s.fail(ctx, "login.key_approval", ev, err)
	}
	s.metrics.Inc("authgw_logins_total", "broker", string(acct.Broker), "stage", "key_approval", "outcome", "ok")
	return tok, nil
}

// ImportToken takes custody of a token the user generated themselves in the
// broker's console (for example an Upstox sandbox token). declaredExpiry may
// only shorten the gateway's view of the token's life.
func (s *Service) ImportToken(ctx context.Context, accountID string, token redact.Secret, declaredExpiry *time.Time) (contract.TokenMetadata, error) {
	ctx = s.ensureCID(ctx)
	s.red.AddSecret(token)
	ev := contract.AuditEvent{AccountRefID: accountID}
	acct, err := s.Account(ctx, accountID)
	if err != nil {
		return contract.TokenMetadata{}, s.fail(ctx, "login.import", ev, err)
	}
	ev.Broker = acct.Broker
	conn, err := s.connector(acct.Broker)
	if err != nil {
		return contract.TokenMetadata{}, s.fail(ctx, "login.import", ev, err)
	}
	switch {
	case !conn.ImportAllowed():
		err = contract.Errorf(contract.CodeUnsupportedCapability, "%s tokens cannot be imported; use the login flow", acct.Broker)
	case len(token.Reveal()) < 16 || len(token.Reveal()) > 8192:
		err = contract.Errorf(contract.CodeInvalidInput, "token length is implausible")
	case declaredExpiry != nil && declaredExpiry.After(s.now().Add(maxDeclaredExpiry)):
		err = contract.Errorf(contract.CodeInvalidInput, "declared expiry is more than %d days away", int(maxDeclaredExpiry.Hours()/24))
	}
	if err != nil {
		return contract.TokenMetadata{}, s.fail(ctx, "login.import", ev, err)
	}
	tok, err := s.installToken(ctx, acct, conn, broker.Grant{AccessToken: token}, contract.SourceManualImport, declaredExpiry)
	if err != nil {
		return contract.TokenMetadata{}, s.fail(ctx, "login.import", ev, err)
	}
	return tok, nil
}

// chooseExpiry picks the earliest expiry any source supports. Every source can
// only shorten the token's trusted life; none can extend it.
func chooseExpiry(now time.Time, conn broker.Connector, g broker.Grant, declared *time.Time) (*time.Time, contract.ExpiryBasis) {
	var best *time.Time
	basis := contract.ExpiryUnknown
	consider := func(t time.Time, b contract.ExpiryBasis) {
		t = t.UTC()
		if best == nil || t.Before(*best) {
			best, basis = &t, b
		}
	}
	if g.ExpiresAt != nil {
		consider(*g.ExpiresAt, contract.ExpiryFromBrokerResponse)
	}
	if t, ok := broker.TokenClaimExpiry(g.AccessToken.Reveal()); ok {
		consider(t, contract.ExpiryFromTokenClaim)
	}
	if t, ok := conn.ExpiryPolicy(now); ok {
		consider(t, contract.ExpiryFromDocumentedPolicy)
	}
	if declared != nil {
		consider(*declared, contract.ExpiryUserDeclared)
	}
	return best, basis
}

// installToken seals a new credential in the vault, records its metadata and
// retires the account's previous token.
func (s *Service) installToken(ctx context.Context, acct contract.BrokerAccountRef, conn broker.Connector, g broker.Grant, src contract.TokenSource, declared *time.Time) (contract.TokenMetadata, error) {
	s.red.AddSecret(g.AccessToken)
	s.red.Add(g.BrokerUserID)
	now := s.now()
	exp, basis := chooseExpiry(now, conn, g, declared)
	if exp == nil {
		return contract.TokenMetadata{}, contract.Errorf(contract.CodeExpiryUnknown, "the token's expiry cannot be determined; declare it explicitly")
	}
	if !now.Add(s.opts.ExpirySkew).Before(*exp) {
		return contract.TokenMetadata{}, contract.Errorf(contract.CodeAuthExpired, "the token has already expired")
	}

	unlock := s.lockAccount(acct.ID)
	defer unlock()

	gen := 1
	prev, err := s.store.CurrentToken(ctx, acct.ID)
	switch {
	case err == nil:
		gen = prev.Generation + 1
		if prev.Status == contract.TokenActive {
			if _, err := s.store.TransitionToken(ctx, prev.ID, []contract.TokenStatus{contract.TokenActive},
				store.TokenTransition{To: contract.TokenSuperseded, At: now, Reason: "reauthorized"}); err != nil {
				return contract.TokenMetadata{}, err
			}
		}
		if err := s.vault.Delete(ctx, prev.ID); err != nil {
			return contract.TokenMetadata{}, err
		}
	case !errors.Is(err, store.ErrNotFound):
		return contract.TokenMetadata{}, err
	}

	id, err := s.newID("tok_")
	if err != nil {
		return contract.TokenMetadata{}, err
	}
	meta := contract.TokenMetadata{
		SchemaVersion: contract.SchemaTokenMetadata,
		ID:            id,
		AccountRefID:  acct.ID,
		Broker:        acct.Broker,
		Mode:          s.mode,
		Generation:    gen,
		Scopes:        conn.Scopes(),
		Status:        contract.TokenActive,
		Source:        src,
		IssuedAt:      now,
		IngestedAt:    now,
		ExpiresAt:     exp,
		ExpiryBasis:   basis,
	}
	if err := meta.Validate(); err != nil {
		return contract.TokenMetadata{}, err
	}
	if err := s.sealCredential(ctx, id, g); err != nil {
		return contract.TokenMetadata{}, err
	}
	if err := s.store.PutToken(ctx, meta); err != nil {
		_ = s.vault.Delete(ctx, id)
		return contract.TokenMetadata{}, err
	}
	s.metrics.Inc("authgw_tokens_installed_total", "broker", string(acct.Broker), "source", string(src))
	s.audit(ctx, contract.AuditEvent{
		Action: "token.install", Broker: acct.Broker, AccountRefID: acct.ID, TokenID: id,
		Detail: map[string]string{"flow": string(src), "expiry_basis": string(basis), "generation": strconv.Itoa(gen), "scopes": scopeList(meta.Scopes)},
	})
	return meta, nil
}
