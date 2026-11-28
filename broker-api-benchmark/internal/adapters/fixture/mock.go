package fixture

import (
	"encoding/json"
	"hash/fnv"
	"io"
	"math/rand/v2"
	"net/http"
	"strconv"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Credential returns the synthetic credential the mock of a broker accepts.
// The values are fixed, public and worthless outside the fixture.
func Credential(b domain.BrokerID) brokers.Credential {
	a, err := brokers.Get(b)
	if err != nil {
		return nil
	}
	c := brokers.Credential{}
	for _, f := range a.Profile().CredentialFields {
		c[f] = brokers.Secret("fixture-" + string(b) + "-" + f)
	}
	return c
}

// Outcome is the mock's decision for one request. The transport that drives
// the mock is responsible for making Latency pass.
type Outcome struct {
	Latency time.Duration
	Status  int
	Header  http.Header
	Body    []byte
	// Hang means the request is never answered.
	Hang bool
	// Reset means the connection is closed without a response.
	Reset bool
}

// Audit is the mock's independent record of what it received.
type Audit struct {
	Requests int
	// BudgetViolations counts requests that exceeded a documented budget and
	// were answered with the broker's rate-limit error.
	BudgetViolations int
	// Arrivals holds the arrival times of every routed request per rate group.
	Arrivals map[string][]time.Time
}

// Mock emulates the REST and stream behaviour of one broker for one
// instrument. It validates requests the way the documentation describes, so a
// wrong method, path, header or instrument key is answered with an error.
type Mock struct {
	broker  domain.BrokerID
	profile brokers.Profile
	script  BrokerScript
	inst    domain.InstrumentRef
	cred    brokers.Credential
	epoch   time.Time
	seed    uint64

	mu         sync.Mutex
	requests   map[domain.Operation]int
	rngs       map[domain.Operation]*rand.Rand
	faultHits  []int
	arrivals   map[string][]time.Time
	violations int
	handled    int
}

// NewMock creates the mock of one broker. epoch is the run start; fault
// windows are offsets from it.
func NewMock(b domain.BrokerID, script BrokerScript, inst domain.InstrumentRef, epoch time.Time, seed uint64) (*Mock, error) {
	a, err := brokers.Get(b)
	if err != nil {
		return nil, err
	}
	if _, err := inst.KeysFor(b); err != nil {
		return nil, err
	}
	return &Mock{
		broker: b, profile: a.Profile(), script: script, inst: inst, cred: Credential(b),
		epoch: epoch, seed: seed,
		requests:  map[domain.Operation]int{},
		rngs:      map[domain.Operation]*rand.Rand{},
		faultHits: make([]int, len(script.REST.Faults)),
		arrivals:  map[string][]time.Time{},
	}, nil
}

// Audit returns a copy of the request log.
func (m *Mock) Audit() Audit {
	m.mu.Lock()
	defer m.mu.Unlock()
	a := Audit{Requests: m.handled, BudgetViolations: m.violations, Arrivals: map[string][]time.Time{}}
	for g, ts := range m.arrivals {
		a.Arrivals[g] = append([]time.Time(nil), ts...)
	}
	return a
}

// Script returns the broker's script.
func (m *Mock) Script() BrokerScript { return m.script }

func streamSeed(seed uint64, parts ...string) uint64 {
	h := fnv.New64a()
	for _, p := range parts {
		_, _ = h.Write([]byte(p))
		_, _ = h.Write([]byte{0})
	}
	return seed ^ h.Sum64()
}

func (m *Mock) rng(op domain.Operation) *rand.Rand {
	r, ok := m.rngs[op]
	if !ok {
		r = rand.New(rand.NewPCG(m.seed, streamSeed(m.seed, string(m.broker), string(op))))
		m.rngs[op] = r
	}
	return r
}

// latency returns the scripted delay of the n-th request (0-based) of op.
func (m *Mock) latency(op domain.Operation, n int) time.Duration {
	l := m.script.REST.Latency
	d := l.Base.D()
	if l.Jitter > 0 {
		d += time.Duration((m.rng(op).Float64()*2 - 1) * float64(l.Jitter))
	}
	if l.TailEvery > 0 && (n+1)%l.TailEvery == 0 {
		d += l.TailExtra.D()
	}
	return d
}

// Handle decides how a request arriving at now is answered.
func (m *Mock) Handle(now time.Time, r *http.Request) Outcome {
	var reqBody []byte
	if r.Body != nil {
		reqBody, _ = io.ReadAll(io.LimitReader(r.Body, 1<<16))
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.handled++

	ep, found, methodOK := m.route(r)
	base := m.script.REST.Latency.Base.D()
	if !found {
		return m.fail(base, "not_found")
	}
	if !methodOK {
		return m.fail(base, "method_not_allowed")
	}
	op := ep.Operation
	n := m.requests[op]
	m.requests[op]++
	lat := m.latency(op, n)

	// The mock enforces the documented budget itself, so a client that
	// exceeded it would see rate-limit errors it did not script.
	if g, err := m.profile.Group(ep.RateGroup); err == nil {
		log := append(m.arrivals[g.Name], now)
		m.arrivals[g.Name] = log
		for _, b := range g.Budgets {
			if countSince(log, now.Add(-b.Window.D())) > b.MaxRequests {
				m.violations++
				return m.fail(lat, FaultRateLimited)
			}
		}
	}
	if !m.authorized(r) {
		return m.fail(lat, FaultAuthError)
	}

	offset := now.Sub(m.epoch)
	tsMode := tsNormal
	noData := false
	for i, f := range m.script.REST.Faults {
		if !f.active(offset, op) {
			continue
		}
		m.faultHits[i]++
		if f.Every > 1 && m.faultHits[i]%f.Every != 0 {
			continue
		}
		switch f.Kind {
		case FaultExtraLatency:
			lat += f.Delay.D()
		case FaultOmitSourceTs:
			tsMode = tsOmit
		case FaultBadSourceTs:
			tsMode = tsBad
		case FaultNoData:
			noData = true
		case FaultHang:
			return Outcome{Hang: true}
		case FaultConnectionReset:
			return Outcome{Latency: lat, Reset: true}
		case FaultMalformedBody:
			return m.reply(lat, http.StatusOK, "<html><body>upstream error</body></html>")
		case FaultRateLimited:
			out := m.fail(lat, FaultRateLimited)
			if f.RetryAfter > 0 {
				out.Header.Set("Retry-After", strconv.Itoa(int(f.RetryAfter.D().Seconds())))
			}
			return out
		default: // auth_error, permission_denied, server_error
			return m.fail(lat, f.Kind)
		}
	}
	if !m.instrumentMatches(r, op, reqBody) {
		return m.fail(lat, "bad_instrument")
	}
	if noData {
		return m.reply(lat, http.StatusOK, m.noDataBody(op))
	}
	return m.reply(lat, http.StatusOK, m.successBody(op, now.Add(-m.script.REST.SourceLag.D()), tsMode, n))
}

// countSince counts entries of an ascending log that are after t.
func countSince(log []time.Time, t time.Time) int {
	n := 0
	for i := len(log) - 1; i >= 0 && log[i].After(t); i-- {
		n++
	}
	return n
}

// reply builds an outcome with a JSON body.
func (m *Mock) reply(lat time.Duration, status int, body string) Outcome {
	h := http.Header{}
	h.Set("Content-Type", "application/json")
	return Outcome{Latency: lat, Status: status, Header: h, Body: []byte(body)}
}

// fail builds the broker-shaped error response for a failure kind.
func (m *Mock) fail(lat time.Duration, kind string) Outcome {
	status, body := m.errorBody(kind)
	return m.reply(lat, status, body)
}

func (m *Mock) route(r *http.Request) (ep brokers.Endpoint, found, methodOK bool) {
	for _, e := range m.profile.Endpoints {
		if e.Path == r.URL.Path {
			return e, true, e.Method == r.Method
		}
	}
	return brokers.Endpoint{}, false, false
}

func (m *Mock) authorized(r *http.Request) bool {
	tok := m.cred["access_token"].Reveal()
	switch m.broker {
	case domain.Zerodha:
		return r.Header.Get("X-Kite-Version") == "3" &&
			r.Header.Get("Authorization") == "token "+m.cred["api_key"].Reveal()+":"+tok
	case domain.Upstox:
		return r.Header.Get("Authorization") == "Bearer "+tok
	case domain.Groww:
		return r.Header.Get("Authorization") == "Bearer "+tok && r.Header.Get("X-API-VERSION") == "1.0"
	case domain.Dhan:
		return r.Header.Get("access-token") == tok && r.Header.Get("client-id") == m.cred["client_id"].Reveal()
	}
	return false
}

func (m *Mock) instrumentMatches(r *http.Request, op domain.Operation, body []byte) bool {
	k := m.inst.BrokerKeys[m.broker]
	q := r.URL.Query()
	switch m.broker {
	case domain.Zerodha:
		return q.Get("i") == k["exchange_tradingsymbol"]
	case domain.Upstox:
		return q.Get("instrument_key") == k["instrument_key"]
	case domain.Groww:
		if q.Get("segment") != k["segment"] {
			return false
		}
		if op == domain.OpQuoteLTP {
			return q.Get("exchange_symbols") == k["exchange"]+"_"+k["trading_symbol"]
		}
		return q.Get("exchange") == k["exchange"] && q.Get("trading_symbol") == k["trading_symbol"]
	case domain.Dhan:
		var req map[string][]int64
		if json.Unmarshal(body, &req) != nil {
			return false
		}
		ids := req[k["exchange_segment"]]
		return len(req) == 1 && len(ids) == 1 && strconv.FormatInt(ids[0], 10) == k["security_id"]
	}
	return false
}
