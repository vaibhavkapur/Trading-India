// Package live reaches the brokers' real hosts for read-only market-data
// requests. It is the only code that can leave the machine, and it refuses to
// be built into a run unless every gate is open:
//
//   - TRADING_MODE=live_read_only and a configuration that says the same;
//   - an explicit consent statement in the environment;
//   - every endpoint and rate budget verified against official documentation;
//   - credentials present in the environment (never in files or flags);
//   - a hard cap on the number of requests per broker.
//
// No test, demo or CI job constructs this environment against a real host.
package live

import (
	"crypto/tls"
	"net"
	"net/http"
	"strings"
	"sync/atomic"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
)

// Transport is the environment name recorded in run metadata.
const Transport = "live"

// ConsentEnv and ConsentValue gate live access.
const (
	ConsentEnv   = "BROKERBENCH_LIVE_CONSENT"
	ConsentValue = "read-only-market-data-on-my-own-account"
)

// CredentialEnv is the environment variable holding one credential field,
// for example BROKERBENCH_ZERODHA_ACCESS_TOKEN.
func CredentialEnv(b domain.BrokerID, field string) string {
	return "BROKERBENCH_" + strings.ToUpper(string(b)) + "_" + strings.ToUpper(field)
}

// Env is the live environment.
type Env struct {
	creds map[domain.BrokerID]brokers.Credential
	caps  map[domain.BrokerID]*atomic.Int64
	limit int64
	// dial is replaced in tests so that nothing leaves the process.
	dial func(fresh bool) http.RoundTripper
}

// Options configures New.
type Options struct {
	Brokers    []domain.BrokerID
	Operations []domain.Operation
	// MaxRequestsPerBroker is the hard request cap.
	MaxRequestsPerBroker int
	// Getenv reads the environment (os.Getenv in production).
	Getenv func(string) string
}

// New opens the gates in order and fails closed at the first that is shut.
func New(o Options) (*Env, error) {
	if got := o.Getenv("TRADING_MODE"); got != string(domain.ModeLiveReadOnly) {
		return nil, domain.EF(domain.CodePermissionDenied, "TRADING_MODE", "live access needs TRADING_MODE=%s, got %q", domain.ModeLiveReadOnly, got)
	}
	if o.Getenv(ConsentEnv) != ConsentValue {
		return nil, domain.EF(domain.CodePermissionDenied, ConsentEnv,
			"live access needs explicit consent: set %s=%s to state that you hold the entitlement and consent to read-only market-data requests on your own account",
			ConsentEnv, ConsentValue)
	}
	if o.MaxRequestsPerBroker < 1 {
		return nil, domain.EF(domain.CodeInvalidInput, "live.max_requests_per_broker", "a positive request cap is required")
	}
	e := &Env{
		creds: map[domain.BrokerID]brokers.Credential{}, caps: map[domain.BrokerID]*atomic.Int64{},
		limit: int64(o.MaxRequestsPerBroker), dial: newTransport,
	}
	for _, b := range o.Brokers {
		a, err := brokers.Get(b)
		if err != nil {
			return nil, err
		}
		p := a.Profile()
		for _, op := range o.Operations {
			if err := brokers.CheckLive(p, op); err != nil {
				return nil, err
			}
		}
		if !strings.HasPrefix(p.LiveBaseURL, "https://") {
			return nil, domain.EF(domain.CodeUnverifiedCapability, "live_base_url", "broker %s has no HTTPS live host", b)
		}
		cred := brokers.Credential{}
		for _, f := range p.CredentialFields {
			name := CredentialEnv(b, f)
			v := o.Getenv(name)
			if v == "" {
				// The variable is named; its value never is.
				return nil, domain.EF(domain.CodePermissionDenied, name, "credential variable is not set")
			}
			cred[f] = brokers.Secret(v)
		}
		e.creds[b] = cred
		e.caps[b] = new(atomic.Int64)
	}
	return e, nil
}

// newTransport dials directly and verifies certificates. It ignores proxy
// settings from the environment: a proxy would add a hop to every measurement
// and another party to every connection.
func newTransport(fresh bool) http.RoundTripper {
	return &http.Transport{
		Proxy:                 nil,
		DialContext:           (&net.Dialer{Timeout: 10 * time.Second, KeepAlive: 30 * time.Second}).DialContext,
		TLSClientConfig:       &tls.Config{MinVersion: tls.VersionTLS12},
		TLSHandshakeTimeout:   10 * time.Second,
		ResponseHeaderTimeout: 30 * time.Second,
		MaxIdleConnsPerHost:   1,
		IdleConnTimeout:       90 * time.Second,
		DisableKeepAlives:     fresh,
		ForceAttemptHTTP2:     true,
	}
}

// Name implements engine.Environment.
func (e *Env) Name() string { return Transport }

// CredentialSource implements engine.Environment.
func (e *Env) CredentialSource() string { return "env" }

// BaseURL is the broker's documented production host.
func (e *Env) BaseURL(b domain.BrokerID) string {
	a, err := brokers.Get(b)
	if err != nil {
		return ""
	}
	return a.Profile().LiveBaseURL
}

// capped counts requests and refuses any beyond the cap.
type capped struct {
	next   http.RoundTripper
	broker domain.BrokerID
	used   *atomic.Int64
	limit  int64
}

func (c *capped) RoundTrip(req *http.Request) (*http.Response, error) {
	if c.used.Add(1) > c.limit {
		return nil, domain.EF(domain.CodeRateBudgetExceeded, "live.max_requests_per_broker",
			"request cap of %d reached for broker %s; aborting", c.limit, c.broker)
	}
	return c.next.RoundTrip(req)
}

// RoundTripper implements engine.Environment.
func (e *Env) RoundTripper(b domain.BrokerID, policy domain.ConnPolicy) (http.RoundTripper, error) {
	used, ok := e.caps[b]
	if !ok {
		return nil, domain.E(domain.CodeInternal, "broker %s was not prepared for live access", b)
	}
	return &capped{next: e.dial(policy == domain.ConnFresh), broker: b, used: used, limit: e.limit}, nil
}

// TickSource implements engine.Environment. Live streaming is not offered.
func (e *Env) TickSource(b domain.BrokerID) (probe.TickSource, error) {
	a, err := brokers.Get(b)
	if err != nil {
		return nil, err
	}
	return nil, brokers.CheckLive(a.Profile(), domain.OpWSTicks)
}

// Credential implements engine.Environment.
func (e *Env) Credential(b domain.BrokerID) (brokers.Credential, error) {
	c, ok := e.creds[b]
	if !ok {
		return nil, domain.EF(domain.CodePermissionDenied, "credential", "no credential for broker %s", b)
	}
	return c, nil
}

// Secrets returns every credential value, for the store's leak check.
func (e *Env) Secrets() []string {
	var out []string
	for _, c := range e.creds {
		for _, v := range c {
			out = append(out, v.Reveal())
		}
	}
	return out
}

// Requests reports how many requests were sent to a broker.
func (e *Env) Requests(b domain.BrokerID) int64 {
	if c, ok := e.caps[b]; ok {
		return min(c.Load(), e.limit)
	}
	return 0
}

// Close implements engine.Environment.
func (e *Env) Close() {}
