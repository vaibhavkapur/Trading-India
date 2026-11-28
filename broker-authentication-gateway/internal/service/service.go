// Package service is the gateway's core: user-driven login, callback
// validation, token custody, scoped handles, expiry, revocation,
// reauthorization, read-only capability checks, health and audit.
//
// One Service runs in exactly one mode. Tokens never leave it: a consumer gets
// a scoped handle and an http.Client whose transport checks the handle, the
// token, the mode, the host and the endpoint's scope on every request before
// it attaches the credential.
package service

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/broker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/vault"
)

// Options configures a Service.
type Options struct {
	Mode       contract.Mode
	Store      store.Store
	Vault      vault.Vault
	Connectors map[contract.Broker]broker.Connector
	Logger     *slog.Logger
	Redactor   *redact.Registry
	Metrics    *Metrics
	// Now is the clock. Nil means the wall clock.
	Now func() time.Time
	// Entropy is the randomness source. Nil means crypto/rand. Anything else
	// is accepted only in fixture mode.
	Entropy io.Reader
	// CallbackBaseURL is the gateway's own base URL; the redirect URI is
	// CallbackBaseURL + "/callback/" + broker.
	CallbackBaseURL    string
	SessionTTL         time.Duration
	MaxPendingSessions int
	// ExpirySkew stops a token being used this close to its recorded expiry.
	ExpirySkew    time.Duration
	CapabilityTTL time.Duration
	// Transport carries consumer and probe requests. Nil means a proxy-less
	// clone of the default transport.
	Transport http.RoundTripper
	// Limiters pace requests per broker. Consumer requests and probes share
	// the broker's limiter with its connector. Nil entries do not limit.
	Limiters map[contract.Broker]*broker.Limiter
}

// Service is the broker authentication gateway core.
type Service struct {
	mode    contract.Mode
	store   store.Store
	vault   vault.Vault
	conns   map[contract.Broker]broker.Connector
	probes  map[contract.Broker]*broker.Client
	log     *slog.Logger
	red     *redact.Registry
	metrics *Metrics
	now     func() time.Time
	entropy io.Reader
	opts    Options
	rt      http.RoundTripper

	mu       sync.Mutex
	acctLock map[string]*sync.Mutex
	denials  map[string]*denialState
}

// New validates options and builds a Service.
func New(o Options) (*Service, error) {
	switch {
	case !o.Mode.Valid():
		return nil, contract.Errorf(contract.CodeConfigInvalid, "service: unknown mode %q", o.Mode)
	case o.Store == nil || o.Vault == nil:
		return nil, contract.Errorf(contract.CodeConfigInvalid, "service: a store and a vault are required")
	case o.Vault.Mode() != o.Mode:
		return nil, contract.Errorf(contract.CodeModeMismatch, "service: vault is for mode %q, gateway is %q", o.Vault.Mode(), o.Mode)
	case o.Entropy != nil && o.Mode != contract.ModeFixture:
		return nil, contract.Errorf(contract.CodeConfigInvalid, "service: a custom entropy source is only allowed in fixture mode")
	}
	for b, c := range o.Connectors {
		if c.Broker() != b || c.Mode() != o.Mode {
			return nil, contract.Errorf(contract.CodeModeMismatch, "service: connector for %s is not configured for mode %q", b, o.Mode)
		}
	}
	if o.Now == nil {
		o.Now = time.Now
	}
	if o.Entropy == nil {
		o.Entropy = rand.Reader
	}
	if o.Logger == nil {
		o.Logger = slog.New(slog.NewTextHandler(io.Discard, nil))
	}
	if o.Redactor == nil {
		o.Redactor = redact.NewRegistry()
	}
	if o.Metrics == nil {
		o.Metrics = NewMetrics()
	}
	if o.SessionTTL <= 0 {
		o.SessionTTL = 10 * time.Minute
	}
	if o.MaxPendingSessions <= 0 {
		o.MaxPendingSessions = 32
	}
	if o.ExpirySkew <= 0 {
		o.ExpirySkew = 60 * time.Second
	}
	if o.CapabilityTTL <= 0 {
		o.CapabilityTTL = 12 * time.Hour
	}
	if o.Transport == nil {
		tr := http.DefaultTransport.(*http.Transport).Clone()
		tr.Proxy = nil
		o.Transport = tr
	}
	o.CallbackBaseURL = strings.TrimSuffix(o.CallbackBaseURL, "/")

	s := &Service{
		mode: o.Mode, store: o.Store, vault: o.Vault, conns: o.Connectors,
		probes: map[contract.Broker]*broker.Client{},
		log:    o.Logger, red: o.Redactor, metrics: o.Metrics,
		now: func() time.Time { return o.Now().UTC() }, entropy: o.Entropy, opts: o, rt: o.Transport,
		acctLock: map[string]*sync.Mutex{}, denials: map[string]*denialState{},
	}
	for b, c := range o.Connectors {
		// Probes and consumer calls may only reach the API host, never the
		// browser-facing login host.
		api := broker.Endpoints{APIBase: c.Endpoints().APIBase}
		pc := broker.NewClient(broker.HostPolicy{Mode: o.Mode, Hosts: api.Hosts()}, o.Transport)
		pc.Observe = s.observeBrokerCall
		pc.Limiter = o.Limiters[b]
		s.probes[b] = pc
	}
	return s, nil
}

// Mode returns the gateway's mode.
func (s *Service) Mode() contract.Mode { return s.mode }

// Metrics returns the metrics registry.
func (s *Service) Metrics() *Metrics { return s.metrics }

// ObserveBrokerCall records a connector's broker call. Connector HTTP clients
// are wired to it.
func (s *Service) ObserveBrokerCall(o broker.Observation) { s.observeBrokerCall(o) }

func (s *Service) observeBrokerCall(o broker.Observation) {
	outcome := "ok"
	switch {
	case o.Err != nil:
		outcome = "error"
	case o.Status >= 500:
		outcome = "http_5xx"
	case o.Status >= 400:
		outcome = "http_4xx"
	}
	s.metrics.Inc("authgw_broker_requests_total", "op", o.Op, "outcome", outcome)
	s.metrics.Observe("authgw_broker_request_duration_seconds", o.Duration.Seconds(), "op", o.Op)
	if o.Attempts > 1 {
		s.metrics.Inc("authgw_broker_request_retries_total", "op", o.Op)
	}
}

func (s *Service) connector(b contract.Broker) (broker.Connector, error) {
	c, ok := s.conns[b]
	if !ok {
		if _, err := contract.ParseBroker(string(b)); err != nil {
			return nil, err
		}
		return nil, contract.Errorf(contract.CodeModeUnsupported, "%s is not available in %s mode", b, s.mode)
	}
	return c, nil
}

// Brokers lists the brokers available in this mode.
func (s *Service) Brokers() []contract.Broker {
	out := make([]contract.Broker, 0, len(s.conns))
	for b := range s.conns {
		out = append(out, b)
	}
	sort.Slice(out, func(i, j int) bool { return out[i] < out[j] })
	return out
}

// lockAccount serialises token changes for one account.
func (s *Service) lockAccount(id string) func() {
	s.mu.Lock()
	l := s.acctLock[id]
	if l == nil {
		l = &sync.Mutex{}
		s.acctLock[id] = l
	}
	s.mu.Unlock()
	l.Lock()
	return l.Unlock
}

func (s *Service) randBytes(n int) ([]byte, error) {
	b := make([]byte, n)
	if _, err := io.ReadFull(s.entropy, b); err != nil {
		return nil, contract.Wrap(contract.CodeInternal, err, "entropy source failed")
	}
	return b, nil
}

func (s *Service) newID(prefix string) (string, error) {
	b, err := s.randBytes(12)
	if err != nil {
		return "", err
	}
	return prefix + hex.EncodeToString(b), nil
}

func (s *Service) newSecretValue() (string, error) {
	b, err := s.randBytes(32)
	if err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(b), nil
}

func sha256Hex(v string) string {
	sum := sha256.Sum256([]byte(v))
	return hex.EncodeToString(sum[:])
}

func constEq(a, b string) bool { return subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1 }

// Correlation IDs.

type cidKey struct{}

var cidRE = regexp.MustCompile(`^[A-Za-z0-9_\-]{8,64}$`)

// WithCorrelationID attaches a correlation ID to the context. Malformed IDs
// are ignored so that a caller cannot inject content into logs.
func WithCorrelationID(ctx context.Context, id string) context.Context {
	if !cidRE.MatchString(id) {
		return ctx
	}
	return context.WithValue(ctx, cidKey{}, id)
}

// CorrelationID reads the correlation ID, if any.
func CorrelationID(ctx context.Context) string {
	id, _ := ctx.Value(cidKey{}).(string)
	return id
}

// ensureCID returns a context that carries a correlation ID. IDs are random
// and carry no account information.
func (s *Service) ensureCID(ctx context.Context) context.Context {
	if CorrelationID(ctx) != "" {
		return ctx
	}
	b, err := s.randBytes(8)
	if err != nil {
		return ctx
	}
	return context.WithValue(ctx, cidKey{}, "cid_"+hex.EncodeToString(b))
}

// EnsureCorrelationID returns a context that carries a correlation ID,
// generating one when the caller supplied none. The HTTP layer uses it so
// that the access log, the response header and the audit trail agree.
func (s *Service) EnsureCorrelationID(ctx context.Context) context.Context { return s.ensureCID(ctx) }

// auditDetailKeys is the allowlist of detail keys an audit event may carry.
// Anything else is dropped, so a new call site cannot leak a payload by
// accident.
var auditDetailKeys = map[string]bool{
	"reason": true, "flow": true, "expiry_basis": true, "handles_revoked": true,
	"broker_revocation": true, "consumer": true, "scopes": true, "generation": true,
	"method": true, "host": true, "scope": true, "suppressed_repeats": true,
	"partial": true, "capabilities": true, "session_id": true, "secret_purged": true,
	"static_ip_configured": true, "static_ip_evidence": true, "source": true,
	"expired": true, "sessions_pruned": true,
}

func (s *Service) audit(ctx context.Context, e contract.AuditEvent) {
	e.At = s.now()
	e.Mode = s.mode
	e.CorrelationID = CorrelationID(ctx)
	if e.Outcome == "" {
		e.Outcome = "ok"
	}
	clean := map[string]string{}
	for k, v := range e.Detail {
		if !auditDetailKeys[k] {
			s.log.Warn("audit detail key dropped", "key_name", k, "action", e.Action)
			continue
		}
		v = s.red.Scrub(v)
		if len(v) > 200 {
			v = strings.ToValidUTF8(v[:200], "")
		}
		clean[k] = v
	}
	e.Detail = clean
	if len(clean) == 0 {
		e.Detail = nil
	}
	stored, err := s.store.AppendAudit(ctx, e)
	if err != nil {
		s.metrics.Inc("authgw_audit_write_failures_total")
		s.log.Error("audit write failed", "action", e.Action, "error", err)
		return
	}
	level := slog.LevelInfo
	if e.Outcome != "ok" {
		level = slog.LevelWarn
	}
	s.log.Log(ctx, level, "audit",
		"seq", stored.Seq, "action", e.Action, "outcome", e.Outcome, "error_code", string(e.ErrorCode),
		"broker", string(e.Broker), "account_ref_id", e.AccountRefID, "token_id", e.TokenID,
		"handle_id", e.HandleID, "cid", e.CorrelationID)
}

// Audit returns redacted audit events after a sequence number.
func (s *Service) Audit(ctx context.Context, afterSeq int64, limit int) ([]contract.AuditEvent, error) {
	if limit <= 0 || limit > 1000 {
		limit = 1000
	}
	return s.store.ListAudit(ctx, afterSeq, limit)
}

// fail records the metric and audit trail for a failed operation and returns
// the error unchanged.
func (s *Service) fail(ctx context.Context, action string, e contract.AuditEvent, err error) error {
	e.Action = action
	e.Outcome = "error"
	if code := contract.CodeOf(err); isDenial(code) {
		e.Outcome = "denied"
	}
	e.ErrorCode = contract.CodeOf(err)
	s.audit(ctx, e)
	return err
}

func isDenial(c contract.Code) bool {
	switch c {
	case contract.CodeInvalidState, contract.CodeSessionExpired, contract.CodeSessionReplayed,
		contract.CodeNonceMismatch, contract.CodeCallbackDenied, contract.CodeAuthRequired,
		contract.CodeAuthExpired, contract.CodeAuthRevoked, contract.CodeExpiryUnknown,
		contract.CodeModeMismatch, contract.CodeScopeDenied, contract.CodeWriteBlocked,
		contract.CodeHostNotAllowed, contract.CodePermissionDenied, contract.CodeUnsupportedCapability,
		contract.CodeModeUnsupported, contract.CodeTooManySessions:
		return true
	}
	return false
}

// notFound maps the store's sentinel to a contract error.
func notFound(err error, what string) error {
	if errors.Is(err, store.ErrNotFound) {
		return contract.Errorf(contract.CodeNotFound, "%s not found", what)
	}
	return err
}

// vaultRecord is the plaintext sealed in the vault for one token.
type vaultRecord struct {
	V            int    `json:"v"`
	AccessToken  string `json:"access_token"`
	BrokerUserID string `json:"broker_user_id,omitempty"`
}

func (s *Service) sealCredential(ctx context.Context, tokenID string, g broker.Grant) error {
	raw, err := json.Marshal(vaultRecord{V: 1, AccessToken: g.AccessToken.Reveal(), BrokerUserID: g.BrokerUserID})
	if err != nil {
		return contract.Errorf(contract.CodeInternal, "cannot encode credential")
	}
	return s.vault.Put(ctx, tokenID, raw)
}

func (s *Service) loadCredential(ctx context.Context, tokenID string) (broker.Credential, error) {
	raw, err := s.vault.Get(ctx, tokenID)
	if err != nil {
		if errors.Is(err, vault.ErrNotFound) {
			return broker.Credential{}, contract.Errorf(contract.CodeAuthRequired, "no credential is held for this token; the user must reauthorize")
		}
		return broker.Credential{}, err
	}
	var rec vaultRecord
	if err := json.Unmarshal(raw, &rec); err != nil || rec.AccessToken == "" {
		return broker.Credential{}, contract.Errorf(contract.CodeVault, "stored credential is corrupt")
	}
	s.red.Add(rec.AccessToken, rec.BrokerUserID)
	return broker.Credential{AccessToken: redact.NewSecret(rec.AccessToken), BrokerUserID: rec.BrokerUserID}, nil
}

func scopeList(scopes []contract.Scope) string {
	parts := make([]string, len(scopes))
	for i, sc := range scopes {
		parts[i] = string(sc)
	}
	return strings.Join(parts, ",")
}
