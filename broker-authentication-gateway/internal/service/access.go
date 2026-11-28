package service

import (
	"context"
	"errors"
	"net/http"
	"net/url"
	"slices"
	"strconv"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/broker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
)

// AccessRequest is what a consumer states about itself when it uses a handle.
type AccessRequest struct {
	// Mode is the mode the consumer believes it is running in. A sandbox
	// consumer cannot use a live handle, or the reverse.
	Mode contract.Mode
	// Consumer must match the consumer the handle was granted to.
	Consumer string
}

// Decision is the outcome of an access check, without any credential.
type Decision struct {
	Allowed  bool           `json:"allowed"`
	Code     contract.Code  `json:"code,omitempty"`
	Message  string         `json:"message,omitempty"`
	Scope    contract.Scope `json:"scope,omitempty"`
	TokenID  string         `json:"token_id,omitempty"`
	HandleID string         `json:"handle_id"`
}

type grant struct {
	conn  broker.Connector
	cred  broker.Credential
	token contract.TokenMetadata
	scope contract.Scope
}

// denialState coalesces repeated identical denials so that a consumer retrying
// in a loop cannot flood the audit trail.
type denialState struct {
	last       time.Time
	suppressed int
}

const denialAuditInterval = time.Minute

// currentToken returns the account's token if it may be used now. A token
// found past its expiry is marked expired and its secret is purged on the
// spot, so the check is also the enforcement.
func (s *Service) currentToken(ctx context.Context, acct contract.BrokerAccountRef) (contract.TokenMetadata, error) {
	tok, err := s.store.CurrentToken(ctx, acct.ID)
	if errors.Is(err, store.ErrNotFound) {
		return contract.TokenMetadata{}, contract.Errorf(contract.CodeAuthRequired, "no token for this account; the user must authorize")
	}
	if err != nil {
		return contract.TokenMetadata{}, err
	}
	if tok.Mode != s.mode {
		return contract.TokenMetadata{}, contract.Errorf(contract.CodeModeMismatch, "token belongs to mode %q, gateway is %q", tok.Mode, s.mode)
	}
	now := s.now()
	if tok.Status == contract.TokenActive && tok.ExpiresAt != nil && !now.Add(s.opts.ExpirySkew).Before(*tok.ExpiresAt) {
		s.expireToken(ctx, tok, "expired")
		tok.Status = contract.TokenExpired
	}
	if err := tok.UsableAt(now, s.opts.ExpirySkew); err != nil {
		return tok, err
	}
	return tok, nil
}

// expireToken marks a token expired and deletes its secret.
func (s *Service) expireToken(ctx context.Context, tok contract.TokenMetadata, reason string) {
	changed, err := s.store.TransitionToken(ctx, tok.ID, []contract.TokenStatus{contract.TokenActive},
		store.TokenTransition{To: contract.TokenExpired, At: s.now(), Reason: reason})
	if err != nil {
		s.log.Error("could not mark token expired", "token_id", tok.ID, "error", err)
	}
	if err := s.vault.Delete(ctx, tok.ID); err != nil {
		s.log.Error("could not purge expired credential", "token_id", tok.ID, "error", err)
	}
	if changed {
		s.metrics.Inc("authgw_tokens_expired_total", "broker", string(tok.Broker), "reason", reason)
		s.audit(ctx, contract.AuditEvent{
			Action: "token.expire", Broker: tok.Broker, AccountRefID: tok.AccountRefID, TokenID: tok.ID,
			Detail: map[string]string{"reason": reason, "secret_purged": "true"},
		})
	}
}

// classify checks the host allowlist and maps the request to a scope. It is
// where writes are blocked in live_read_only and where endpoints such as
// static-IP changes are refused in every mode.
func (s *Service) classify(conn broker.Connector, method string, u *url.URL) (contract.Scope, error) {
	if err := s.probes[conn.Broker()].Policy.Check(u); err != nil {
		return "", err
	}
	c := conn.Classify(method, u)
	if c.Denied != "" {
		return "", contract.Errorf(contract.CodeWriteBlocked, "request refused: %s", c.Denied)
	}
	if !c.Known {
		return "", contract.Errorf(contract.CodeScopeDenied, "%s endpoint is not classified; unclassified endpoints are denied", conn.Broker())
	}
	if !c.Scope.AllowedIn(s.mode) {
		return c.Scope, contract.Errorf(contract.CodeWriteBlocked, "scope %s is never available in %s mode", c.Scope, s.mode)
	}
	if !slices.Contains(conn.Scopes(), c.Scope) {
		return c.Scope, contract.Errorf(contract.CodeScopeDenied, "scope %s is not available for %s in %s mode", c.Scope, conn.Broker(), s.mode)
	}
	return c.Scope, nil
}

// authorize is the single decision point for consumer requests.
func (s *Service) authorize(ctx context.Context, handleID string, ar AccessRequest, method string, u *url.URL) (grant, contract.ScopedHandle, error) {
	h, err := s.store.GetHandle(ctx, handleID)
	if errors.Is(err, store.ErrNotFound) {
		return grant{}, h, contract.Errorf(contract.CodeNotFound, "handle not found")
	}
	if err != nil {
		return grant{}, h, err
	}
	now := s.now()
	switch {
	case h.Status != contract.HandleActive:
		return grant{}, h, contract.Errorf(contract.CodeAuthRevoked, "handle was revoked; access must be granted again")
	case ar.Mode != s.mode || h.Mode != s.mode:
		return grant{}, h, contract.Errorf(contract.CodeModeMismatch, "handle is for %s mode and cannot be used for %s", h.Mode, ar.Mode)
	case ar.Consumer != h.Consumer:
		return grant{}, h, contract.Errorf(contract.CodePermissionDenied, "handle was granted to a different consumer")
	case h.ExpiresAt != nil && !now.Before(*h.ExpiresAt):
		return grant{}, h, contract.Errorf(contract.CodeAuthExpired, "handle has expired; access must be granted again")
	}
	acct, err := s.Account(ctx, h.AccountRefID)
	if err != nil {
		return grant{}, h, err
	}
	conn, err := s.connector(acct.Broker)
	if err != nil {
		return grant{}, h, err
	}
	tok, err := s.currentToken(ctx, acct)
	if err != nil {
		return grant{}, h, err
	}
	scope, err := s.classify(conn, method, u)
	if err != nil {
		return grant{}, h, err
	}
	if !slices.Contains(h.Scopes, scope) || !slices.Contains(tok.Scopes, scope) {
		return grant{}, h, contract.Errorf(contract.CodeScopeDenied, "handle does not hold scope %s", scope)
	}
	cred, err := s.loadCredential(ctx, tok.ID)
	if err != nil {
		return grant{}, h, err
	}
	return grant{conn: conn, cred: cred, token: tok, scope: scope}, h, nil
}

// decide runs authorize and records the outcome.
func (s *Service) decide(ctx context.Context, handleID string, ar AccessRequest, method string, u *url.URL) (grant, error) {
	start := time.Now()
	g, h, err := s.authorize(ctx, handleID, ar, method, u)
	s.metrics.Observe("authgw_access_decision_duration_seconds", time.Since(start).Seconds())
	brokerLabel := string(h.Broker)
	if brokerLabel == "" {
		brokerLabel = "unknown"
	}
	if err == nil {
		s.metrics.Inc("authgw_access_decisions_total", "broker", brokerLabel, "decision", "allow", "code", "")
		return g, nil
	}
	code := contract.CodeOf(err)
	s.metrics.Inc("authgw_access_decisions_total", "broker", brokerLabel, "decision", "deny", "code", string(code))
	s.auditDenial(ctx, handleID, h, code, method, u)
	return grant{}, err
}

func (s *Service) auditDenial(ctx context.Context, handleID string, h contract.ScopedHandle, code contract.Code, method string, u *url.URL) {
	key := handleID + "|" + string(code)
	now := s.now()
	s.mu.Lock()
	st := s.denials[key]
	if st == nil {
		if len(s.denials) > 4096 {
			s.denials = map[string]*denialState{}
		}
		st = &denialState{}
		s.denials[key] = st
	}
	if !st.last.IsZero() && now.Sub(st.last) < denialAuditInterval {
		st.suppressed++
		s.mu.Unlock()
		return
	}
	suppressed := st.suppressed
	st.last, st.suppressed = now, 0
	s.mu.Unlock()

	detail := map[string]string{"method": method, "consumer": h.Consumer}
	if u != nil {
		// Host only. Paths and queries can carry order or account details.
		detail["host"] = u.Hostname()
	}
	if suppressed > 0 {
		detail["suppressed_repeats"] = strconv.Itoa(suppressed)
	}
	s.audit(ctx, contract.AuditEvent{
		Action: "access.deny", Outcome: "denied", ErrorCode: code, Broker: h.Broker,
		AccountRefID: h.AccountRefID, HandleID: handleID, Detail: detail,
	})
}

// Check is a dry run of the access decision for a request. It returns no
// credential and makes no broker call.
func (s *Service) Check(ctx context.Context, handleID string, ar AccessRequest, method, rawURL string) Decision {
	ctx = s.ensureCID(ctx)
	d := Decision{HandleID: handleID}
	u, err := url.Parse(rawURL)
	if err != nil {
		d.Code, d.Message = contract.CodeInvalidInput, "malformed URL"
		return d
	}
	g, err := s.decide(ctx, handleID, ar, method, u)
	if err != nil {
		d.Code = contract.CodeOf(err)
		var ce *contract.Error
		if errors.As(err, &ce) {
			d.Message = ce.Message
		}
		return d
	}
	d.Allowed, d.Scope, d.TokenID = true, g.scope, g.token.ID
	return d
}

// credentialHeaders are stripped from consumer requests before the gateway
// attaches its own. A consumer cannot smuggle a different credential through.
var credentialHeaders = []string{"Authorization", "Proxy-Authorization", "Cookie", "access-token", "client-id", "x-api-key"}

type transport struct {
	svc      *Service
	handleID string
	ar       AccessRequest
}

// RoundTrip implements http.RoundTripper. The decision is made per request, so
// expiry and revocation take effect on the very next call even for a client
// that was handed out earlier.
func (t *transport) RoundTrip(req *http.Request) (*http.Response, error) {
	ctx := t.svc.ensureCID(req.Context())
	g, err := t.svc.decide(ctx, t.handleID, t.ar, req.Method, req.URL)
	if err != nil {
		return nil, err
	}
	out := req.Clone(ctx)
	for _, h := range credentialHeaders {
		out.Header.Del(h)
	}
	g.conn.Authorize(out, g.cred)
	if err := t.svc.opts.Limiters[g.conn.Broker()].Wait(ctx); err != nil {
		return nil, err
	}
	start := time.Now()
	resp, err := t.svc.rt.RoundTrip(out)
	t.svc.observeBrokerCall(broker.Observation{Op: string(g.conn.Broker()) + ".consumer." + string(g.scope), Duration: time.Since(start), Err: err, Attempts: 1, Status: statusOf(resp)})
	if err != nil {
		return nil, contract.Errorf(contract.CodeSourceUnavailable, "%s request failed in transport", g.conn.Broker()).AsRetryable()
	}
	switch resp.StatusCode {
	case http.StatusUnauthorized:
		t.svc.brokerRejected(ctx, g.token)
	case http.StatusTooManyRequests:
		// Passed through to the consumer, and counted so that it shows up.
		t.svc.metrics.Inc("authgw_broker_rate_limited_total", "broker", string(g.conn.Broker()))
	}
	return resp, nil
}

func statusOf(resp *http.Response) int {
	if resp == nil {
		return 0
	}
	return resp.StatusCode
}

// brokerRejected handles a 401 from the broker: the token was ended on the
// broker's side (master logout, early expiry). It is treated as expired, so
// the user must reauthorize and the stale secret is purged.
func (s *Service) brokerRejected(ctx context.Context, tok contract.TokenMetadata) {
	unlock := s.lockAccount(tok.AccountRefID)
	defer unlock()
	s.expireToken(ctx, tok, "broker_rejected_401")
}

// Client returns an HTTP client bound to a scoped handle. It never follows
// redirects, so a credential cannot be carried to another host.
func (s *Service) Client(handleID string, ar AccessRequest) *http.Client {
	return &http.Client{
		Transport:     &transport{svc: s, handleID: handleID, ar: ar},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		Timeout:       30 * time.Second,
	}
}
