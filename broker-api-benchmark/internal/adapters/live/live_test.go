package live

import (
	"net/http"
	"strings"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

type env map[string]string

func (e env) get(k string) string { return e[k] }

func open() env {
	return env{
		"TRADING_MODE": "live_read_only", ConsentEnv: ConsentValue,
		"BROKERBENCH_ZERODHA_API_KEY": "key-value-1", "BROKERBENCH_ZERODHA_ACCESS_TOKEN": "token-value-2",
	}
}

func options(e env) Options {
	return Options{
		Brokers: []domain.BrokerID{domain.Zerodha}, Operations: []domain.Operation{domain.OpQuoteFull},
		MaxRequestsPerBroker: 2, Getenv: e.get,
	}
}

// Nothing in this file contacts a network: the environment is constructed
// and its transport is replaced before any request is made.
func TestEveryGateMustBeOpen(t *testing.T) {
	cases := []struct {
		name   string
		mutate func(env, *Options)
		want   domain.ErrorCode
		field  string
	}{
		{"mode unset", func(e env, _ *Options) { delete(e, "TRADING_MODE") }, domain.CodePermissionDenied, "TRADING_MODE"},
		{"mode fixture", func(e env, _ *Options) { e["TRADING_MODE"] = "fixture" }, domain.CodePermissionDenied, "TRADING_MODE"},
		{"no consent", func(e env, _ *Options) { delete(e, ConsentEnv) }, domain.CodePermissionDenied, ConsentEnv},
		{"wrong consent", func(e env, _ *Options) { e[ConsentEnv] = "yes" }, domain.CodePermissionDenied, ConsentEnv},
		{"no cap", func(_ env, o *Options) { o.MaxRequestsPerBroker = 0 }, domain.CodeInvalidInput, "live.max_requests_per_broker"},
		{"missing token", func(e env, _ *Options) { delete(e, "BROKERBENCH_ZERODHA_ACCESS_TOKEN") }, domain.CodePermissionDenied, "BROKERBENCH_ZERODHA_ACCESS_TOKEN"},
		{"unverified broker", func(_ env, o *Options) { o.Brokers = []domain.BrokerID{domain.Dhan} }, domain.CodeUnverifiedCapability, "endpoint"},
		{"stream", func(_ env, o *Options) { o.Operations = []domain.Operation{domain.OpWSTicks} }, domain.CodeUnsupportedCapability, "endpoint"},
		{"unknown broker", func(_ env, o *Options) { o.Brokers = []domain.BrokerID{"nse"} }, domain.CodeInvalidInput, "broker"},
	}
	for _, tc := range cases {
		e := open()
		o := options(e)
		tc.mutate(e, &o)
		_, err := New(o)
		de, ok := err.(*domain.Error)
		if !ok || de.Code != tc.want || de.Field != tc.field {
			t.Errorf("%s: got %v, want %s on %s", tc.name, err, tc.want, tc.field)
		}
		if err != nil && (strings.Contains(err.Error(), "key-value-1") || strings.Contains(err.Error(), "token-value-2")) {
			t.Errorf("%s: the error message contains a credential value", tc.name)
		}
	}
}

type countingRT struct{ n int }

func (c *countingRT) RoundTrip(*http.Request) (*http.Response, error) {
	c.n++
	return &http.Response{StatusCode: 200, Body: http.NoBody, Header: http.Header{}}, nil
}

func TestEnvironmentAndRequestCap(t *testing.T) {
	e, err := New(options(open()))
	if err != nil {
		t.Fatal(err)
	}
	inner := &countingRT{}
	e.dial = func(bool) http.RoundTripper { return inner }

	if e.Name() != Transport || e.CredentialSource() != "env" || e.BaseURL(domain.Zerodha) != "https://api.kite.trade" {
		t.Fatalf("environment %s %s %s", e.Name(), e.CredentialSource(), e.BaseURL(domain.Zerodha))
	}
	c, err := e.Credential(domain.Zerodha)
	if err != nil || c["api_key"].Reveal() != "key-value-1" || c["access_token"].Reveal() != "token-value-2" {
		t.Fatalf("credential: %v", err)
	}
	if _, err := e.Credential(domain.Groww); domain.CodeOf(err) != domain.CodePermissionDenied {
		t.Fatalf("credential of a broker that was not prepared: %v", err)
	}
	if got := e.Secrets(); len(got) != 2 {
		t.Fatalf("secrets for the leak check: %d", len(got))
	}
	if _, err := e.TickSource(domain.Zerodha); domain.CodeOf(err) != domain.CodeUnsupportedCapability {
		t.Fatalf("live stream: %v", err)
	}
	if _, err := e.RoundTripper(domain.Groww, domain.ConnReuse); err == nil {
		t.Fatal("a transport was handed out for a broker that was not prepared")
	}

	// The cap is shared by every stream of the broker and is hard.
	rt1, _ := e.RoundTripper(domain.Zerodha, domain.ConnReuse)
	rt2, _ := e.RoundTripper(domain.Zerodha, domain.ConnFresh)
	req, _ := http.NewRequest(http.MethodGet, "https://api.kite.trade/quote", nil)
	for i, rt := range []http.RoundTripper{rt1, rt2} {
		if _, err := rt.RoundTrip(req); err != nil {
			t.Fatalf("request %d within the cap: %v", i+1, err)
		}
	}
	for _, rt := range []http.RoundTripper{rt1, rt2} {
		if _, err := rt.RoundTrip(req); domain.CodeOf(err) != domain.CodeRateBudgetExceeded {
			t.Fatalf("request beyond the cap: %v", err)
		}
	}
	if inner.n != 2 || e.Requests(domain.Zerodha) != 2 {
		t.Fatalf("%d requests reached the transport (reported %d), want 2", inner.n, e.Requests(domain.Zerodha))
	}
}

func TestProductionTransportIsDirectAndVerifiesTLS(t *testing.T) {
	tr, ok := newTransport(true).(*http.Transport)
	if !ok {
		t.Fatal("unexpected transport type")
	}
	if tr.Proxy != nil || tr.TLSClientConfig.InsecureSkipVerify || tr.TLSClientConfig.MinVersion < 0x0303 || !tr.DisableKeepAlives {
		t.Fatalf("transport %+v", tr)
	}
	if newTransport(false).(*http.Transport).DisableKeepAlives {
		t.Fatal("the reuse policy must keep connections alive")
	}
	if CredentialEnv(domain.Dhan, "client_id") != "BROKERBENCH_DHAN_CLIENT_ID" {
		t.Fatal("credential variable name")
	}
}
