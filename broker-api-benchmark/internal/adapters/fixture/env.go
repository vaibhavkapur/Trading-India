package fixture

import (
	"net/http"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
)

// Fixture transports.
const (
	// TransportSimulated answers in virtual time without any socket.
	TransportSimulated = "simulated"
	// TransportLoopback uses real TLS sockets on 127.0.0.1 in real time.
	TransportLoopback = "loopback"
)

// Env is the fixture environment of a run: one mock per broker and the
// transport that reaches it.
type Env struct {
	transport string
	clk       clock.Clock
	mocks     map[domain.BrokerID]*Mock
	loops     map[domain.BrokerID]*Loopback
}

// NewEnv builds mocks for the given brokers. epoch must be the run start.
func NewEnv(clk clock.Clock, transport string, sc Scenario, inst domain.InstrumentRef, bs []domain.BrokerID, epoch time.Time, seed uint64) (*Env, error) {
	switch transport {
	case TransportSimulated:
		if !clk.IsVirtual() {
			return nil, domain.E(domain.CodeInternal, "the simulated transport needs a virtual clock")
		}
	case TransportLoopback:
		if clk.IsVirtual() {
			return nil, domain.E(domain.CodeInternal, "the loopback transport needs a real clock")
		}
	default:
		return nil, domain.EF(domain.CodeInvalidInput, "fixture.transport", "unknown fixture transport %q", transport)
	}
	e := &Env{transport: transport, clk: clk, mocks: map[domain.BrokerID]*Mock{}, loops: map[domain.BrokerID]*Loopback{}}
	for _, b := range bs {
		script, ok := sc.Brokers[b]
		if !ok {
			e.Close()
			return nil, domain.EF(domain.CodeInvalidInput, "scenario_file", "scenario %s has no script for broker %s", sc.ID, b)
		}
		m, err := NewMock(b, script, inst, epoch, seed)
		if err != nil {
			e.Close()
			return nil, err
		}
		e.mocks[b] = m
		if transport == TransportLoopback {
			e.loops[b] = NewLoopback(m)
		}
	}
	return e, nil
}

// Name is the transport name recorded in run metadata.
func (e *Env) Name() string { return e.transport }

// CredentialSource says where credentials come from.
func (e *Env) CredentialSource() string { return "fixture" }

// Mock returns the mock of a broker, for audits.
func (e *Env) Mock(b domain.BrokerID) *Mock { return e.mocks[b] }

// BaseURL is where a broker's mock is reached. Simulated hosts use the
// reserved .invalid top-level domain, which can never resolve.
func (e *Env) BaseURL(b domain.BrokerID) string {
	if l, ok := e.loops[b]; ok {
		return l.URL()
	}
	return "https://" + string(b) + ".fixture.invalid"
}

// RoundTripper returns a transport for one probing stream.
func (e *Env) RoundTripper(b domain.BrokerID, policy domain.ConnPolicy) (http.RoundTripper, error) {
	m, ok := e.mocks[b]
	if !ok {
		return nil, domain.E(domain.CodeInternal, "no fixture for broker %s", b)
	}
	fresh := policy == domain.ConnFresh
	if l, ok := e.loops[b]; ok {
		return l.Transport(fresh), nil
	}
	return &SimTransport{clk: e.clk, mock: m, fresh: fresh}, nil
}

// TickSource returns the broker's fixture tick stream.
func (e *Env) TickSource(b domain.BrokerID) (probe.TickSource, error) {
	m, ok := e.mocks[b]
	if !ok {
		return nil, domain.E(domain.CodeInternal, "no fixture for broker %s", b)
	}
	if !m.feed().scripted() {
		return nil, domain.EF(domain.CodeMissingCapability, "scenario_file", "the scenario scripts no tick stream for broker %s", b)
	}
	cred := Credential(b)
	if l, ok := e.loops[b]; ok {
		h := http.Header{}
		h.Set("Authorization", "Bearer "+cred["access_token"].Reveal())
		return &probe.WSSource{
			URL:        "wss" + strings.TrimPrefix(l.URL(), "https") + probe.FeedPath,
			Header:     h,
			HTTPClient: &http.Client{Transport: l.Transport(true)},
		}, nil
	}
	return &SimFeed{clk: e.clk, f: m.feed(), authorized: true}, nil
}

// Credential returns the synthetic credential of a broker.
func (e *Env) Credential(b domain.BrokerID) (brokers.Credential, error) {
	return Credential(b), nil
}

// Close shuts down any loopback servers.
func (e *Env) Close() {
	for _, l := range e.loops {
		l.Close()
	}
}
