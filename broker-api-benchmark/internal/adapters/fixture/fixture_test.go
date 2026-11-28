package fixture_test

import (
	"context"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/fixture"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/testkit"
)

func newMock(t *testing.T, b domain.BrokerID, faults ...fixture.RESTFault) *fixture.Mock {
	t.Helper()
	script := testkit.Script(40 * time.Millisecond)
	script.REST.Faults = faults
	m, err := fixture.NewMock(b, script, testkit.Instrument(), testkit.Epoch, 1)
	if err != nil {
		t.Fatal(err)
	}
	return m
}

func request(t *testing.T, b domain.BrokerID, op domain.Operation, cred brokers.Credential) *http.Request {
	t.Helper()
	a, _ := brokers.Get(b)
	req, err := a.BuildRequest(context.Background(), "https://"+string(b)+".fixture.invalid", op, testkit.Instrument(), cred)
	if err != nil {
		t.Fatal(err)
	}
	return req
}

func parse(b domain.BrokerID, op domain.Operation, out fixture.Outcome) brokers.Parsed {
	a, _ := brokers.Get(b)
	return a.Parse(op, testkit.Instrument(), out.Status, out.Header, out.Body)
}

var restOps = []domain.Operation{domain.OpQuoteLTP, domain.OpQuoteFull}

// What an adapter builds, the mock accepts; what the mock answers, the
// adapter parses. The source timestamp is the mock's clock minus the
// scripted lag, cut to the broker's resolution.
func TestAdapterAndMockAgree(t *testing.T) {
	for _, b := range domain.AllBrokers() {
		a, _ := brokers.Get(b)
		for _, op := range restOps {
			t.Run(fmt.Sprintf("%s/%s", b, op), func(t *testing.T) {
				m := newMock(t, b)
				now := testkit.Epoch.Add(10*time.Second + 789*time.Millisecond)
				out := m.Handle(now, request(t, b, op, fixture.Credential(b)))
				if out.Status != 200 || out.Latency != 40*time.Millisecond {
					t.Fatalf("status %d after %s: %s", out.Status, out.Latency, out.Body)
				}
				p := parse(b, op, out)
				if p.Status != domain.StatusOK || p.SourceTsInvalid {
					t.Fatalf("parsed %+v from %s", p, out.Body)
				}
				ep, _ := a.Profile().Endpoint(op)
				if ep.SourceTs == domain.SourceTsNone {
					if p.SourceTs != nil {
						t.Fatalf("%s carries no source timestamp, got %s", ep, p.SourceTs)
					}
					return
				}
				want := now.Add(-300 * time.Millisecond).Truncate(ep.SourceTsResolution.D())
				if p.SourceTs == nil || !p.SourceTs.Equal(want) {
					t.Fatalf("source timestamp %v, want %s", p.SourceTs, want)
				}
			})
		}
	}
}

func TestMockAnswersFaultsInEachBrokersOwnErrorShape(t *testing.T) {
	cases := []struct {
		kind    string
		status  domain.Status
		invalid bool
	}{
		{fixture.FaultRateLimited, domain.StatusRateLimited, false},
		{fixture.FaultAuthError, domain.StatusAuthError, false},
		{fixture.FaultPermissionDenied, domain.StatusPermissionDenied, false},
		{fixture.FaultServerError, domain.StatusServerError, false},
		{fixture.FaultMalformedBody, domain.StatusMalformedResponse, false},
		{fixture.FaultNoData, domain.StatusNoData, false},
		{fixture.FaultOmitSourceTs, domain.StatusOK, false},
		{fixture.FaultBadSourceTs, domain.StatusOK, true},
	}
	for _, b := range domain.AllBrokers() {
		for _, tc := range cases {
			t.Run(fmt.Sprintf("%s/%s", b, tc.kind), func(t *testing.T) {
				m := newMock(t, b, fixture.RESTFault{Kind: tc.kind, RetryAfter: testkit.Dur(9 * time.Second)})
				out := m.Handle(testkit.Epoch.Add(time.Second), request(t, b, domain.OpQuoteFull, fixture.Credential(b)))
				p := parse(b, domain.OpQuoteFull, out)
				if p.Status != tc.status || p.SourceTsInvalid != tc.invalid {
					t.Fatalf("parsed %+v from HTTP %d %s", p, out.Status, out.Body)
				}
				if p.SourceTs != nil {
					t.Fatalf("a source timestamp appeared under fault %s", tc.kind)
				}
				if tc.kind == fixture.FaultRateLimited && (out.Status != http.StatusTooManyRequests || p.RetryAfter != 9*time.Second) {
					t.Fatalf("HTTP %d with Retry-After %s", out.Status, p.RetryAfter)
				}
			})
		}
	}
}

func TestMockValidatesRequests(t *testing.T) {
	for _, b := range domain.AllBrokers() {
		t.Run(string(b), func(t *testing.T) {
			at := func(i int) time.Time { return testkit.Epoch.Add(time.Duration(i) * 5 * time.Second) }
			m := newMock(t, b)

			// Wrong credential.
			bad := brokers.Credential{}
			for k := range fixture.Credential(b) {
				bad[k] = "wrong"
			}
			if p := parse(b, domain.OpQuoteFull, m.Handle(at(1), request(t, b, domain.OpQuoteFull, bad))); p.Status != domain.StatusAuthError {
				t.Errorf("wrong credential: %s", p.Status)
			}
			// Wrong method.
			req := request(t, b, domain.OpQuoteFull, fixture.Credential(b))
			req.Method = http.MethodDelete
			if out := m.Handle(at(2), req); out.Status != http.StatusMethodNotAllowed {
				t.Errorf("wrong method: HTTP %d", out.Status)
			}
			// A path that is not a quote endpoint, such as an order.
			req = request(t, b, domain.OpQuoteFull, fixture.Credential(b))
			req.URL.Path = "/orders"
			if out := m.Handle(at(3), req); out.Status != http.StatusNotFound {
				t.Errorf("unknown path: HTTP %d", out.Status)
			}
			// Another instrument.
			req = request(t, b, domain.OpQuoteFull, fixture.Credential(b))
			if b == domain.Dhan {
				req.Body = http.NoBody
			} else {
				req.URL.RawQuery = "i=NSE:OTHER&instrument_key=OTHER&segment=CASH&exchange=NSE&trading_symbol=OTHER"
			}
			if p := parse(b, domain.OpQuoteFull, m.Handle(at(4), req)); p.Status == domain.StatusOK {
				t.Error("a request for another instrument was answered with a quote")
			}
			if a := m.Audit(); a.Requests != 4 || a.BudgetViolations != 0 {
				t.Errorf("audit %+v", a)
			}
		})
	}
}

// The mock enforces the documented budget on its own clock, independently of
// the client's limiter.
func TestMockEnforcesDocumentedBudget(t *testing.T) {
	m := newMock(t, domain.Zerodha) // 1 quote request per second
	send := func(offset time.Duration, op domain.Operation) domain.Status {
		return parse(domain.Zerodha, op, m.Handle(testkit.Epoch.Add(offset), request(t, domain.Zerodha, op, fixture.Credential(domain.Zerodha)))).Status
	}
	if st := send(0, domain.OpQuoteFull); st != domain.StatusOK {
		t.Fatalf("first request: %s", st)
	}
	// LTP shares the quote budget.
	if st := send(999*time.Millisecond, domain.OpQuoteLTP); st != domain.StatusRateLimited {
		t.Fatalf("second request within the same second: %s, want rate_limited", st)
	}
	if st := send(2*time.Second, domain.OpQuoteFull); st != domain.StatusOK {
		t.Fatalf("request after the window: %s", st)
	}
	a := m.Audit()
	if a.BudgetViolations != 1 || len(a.Arrivals["quote"]) != 3 {
		t.Fatalf("audit %+v", a)
	}
}

func TestMockIsDeterministic(t *testing.T) {
	script := testkit.Script(40 * time.Millisecond)
	script.REST.Latency.Jitter = testkit.Dur(10 * time.Millisecond)
	run := func(seed uint64) []time.Duration {
		m, err := fixture.NewMock(domain.Groww, script, testkit.Instrument(), testkit.Epoch, seed)
		if err != nil {
			t.Fatal(err)
		}
		var out []time.Duration
		for i := range 20 {
			o := m.Handle(testkit.Epoch.Add(time.Duration(i)*time.Second), request(t, domain.Groww, domain.OpQuoteFull, fixture.Credential(domain.Groww)))
			if o.Latency < 30*time.Millisecond || o.Latency > 50*time.Millisecond {
				t.Fatalf("latency %s outside base +/- jitter", o.Latency)
			}
			out = append(out, o.Latency)
		}
		return out
	}
	a, b, c := run(7), run(7), run(8)
	same, differs := true, false
	for i := range a {
		same = same && a[i] == b[i]
		differs = differs || a[i] != c[i]
	}
	if !same || !differs {
		t.Fatalf("same seed must repeat (%v) and another seed must differ (%v)", same, differs)
	}
}

func TestScenarioValidation(t *testing.T) {
	dir := t.TempDir()
	write := func(body string) string {
		p := filepath.Join(dir, "s.json")
		if err := os.WriteFile(p, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
		return p
	}
	head := `{"schema_version":"fault_script/v1","id":"s","description":"d","brokers":{"zerodha":`
	cases := []struct {
		name, body string
		want       domain.ErrorCode
	}{
		{"valid", head + `{"rest":{"latency":{"base":"10ms"}},"stream":{"tick_interval":"0s","delivery":{"base":"0s"}}}}}`, ""},
		{"schema", `{"schema_version":"fault_script/v2","id":"s","description":"d","brokers":{}}`, domain.CodeUnsupportedSchema},
		{"misspelt field", head + `{"rest":{"latency":{"base":"10ms"},"fualts":[]},"stream":{"tick_interval":"0s","delivery":{"base":"0s"}}}}}`, domain.CodeInvalidInput},
		{"unknown fault", head + `{"rest":{"latency":{"base":"10ms"},"faults":[{"kind":"explode","from":"0s"}]},"stream":{"tick_interval":"0s","delivery":{"base":"0s"}}}}}`, domain.CodeInvalidInput},
		{"jitter above base", head + `{"rest":{"latency":{"base":"10ms","jitter":"20ms"}},"stream":{"tick_interval":"0s","delivery":{"base":"0s"}}}}}`, domain.CodeInvalidInput},
		{"delay missing", head + `{"rest":{"latency":{"base":"10ms"},"faults":[{"kind":"extra_latency","from":"0s"}]},"stream":{"tick_interval":"0s","delivery":{"base":"0s"}}}}}`, domain.CodeInvalidInput},
		{"unknown broker", `{"schema_version":"fault_script/v1","id":"s","description":"d","brokers":{"nse":{"rest":{"latency":{"base":"1ms"}},"stream":{"tick_interval":"0s","delivery":{"base":"0s"}}}}}`, domain.CodeInvalidInput},
	}
	for _, tc := range cases {
		_, err := fixture.LoadScenario(write(tc.body))
		if got := domain.CodeOf(err); got != tc.want {
			t.Errorf("%s: %v, want code %q", tc.name, err, tc.want)
		}
	}
	if _, err := fixture.LoadScenario(filepath.Join(dir, "missing.json")); domain.CodeOf(err) != domain.CodeSourceUnavailable {
		t.Errorf("missing file: %v", err)
	}
}
