package mode

import (
	"errors"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strconv"
	"testing"
)

func TestParse(t *testing.T) {
	if m, err := Parse(""); err != nil || m != Fixture {
		t.Fatalf("default = %v, %v", m, err)
	}
	for _, s := range []string{"live", "production", "prod", "real"} {
		if _, err := Parse(s); !errors.Is(err, ErrLiveProhibited) {
			t.Errorf("Parse(%q) = %v; want ErrLiveProhibited", s, err)
		}
	}
	if _, err := Parse("FIXTURE"); !errors.Is(err, ErrUnknown) {
		t.Error("case-variant mode accepted")
	}
}

func TestFromEnv(t *testing.T) {
	t.Setenv(EnvVar, "")
	if m, err := FromEnv(); err != nil || m != Fixture {
		t.Fatalf("FromEnv default = %v, %v", m, err)
	}
	t.Setenv(EnvVar, "live")
	if _, err := FromEnv(); !errors.Is(err, ErrLiveProhibited) {
		t.Fatalf("live accepted: %v", err)
	}
	for _, s := range []string{"sandbox", "live_read_only"} {
		t.Setenv(EnvVar, s)
		if _, err := FromEnv(); !errors.Is(err, ErrNotImplemented) {
			t.Fatalf("%s started: %v", s, err)
		}
	}
}

func TestNoModeAllowsBrokerWrites(t *testing.T) {
	for _, m := range []Mode{Fixture, Paper, LiveReadOnly, Sandbox} {
		if m.AllowsBrokerWrites() {
			t.Errorf("%s allows broker writes", m)
		}
	}
	if LiveReadOnly.AllowsSimulatedOrders() {
		t.Error("live_read_only may not feed the paper path")
	}
}

func TestCrossModeRejected(t *testing.T) {
	if err := Fixture.Check("fixture"); err != nil {
		t.Fatal(err)
	}
	for _, rec := range []string{"paper", "sandbox", "live_read_only", ""} {
		if err := Fixture.Check(rec); !errors.Is(err, ErrCrossMode) {
			t.Errorf("Check(%q) = %v; want ErrCrossMode", rec, err)
		}
	}
	if err := Paper.Check("live"); !errors.Is(err, ErrLiveProhibited) {
		t.Errorf("live record: %v", err)
	}
}

func TestEgress(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(204) }))
	defer srv.Close()
	u, _ := url.Parse(srv.URL)
	port, _ := strconv.Atoi(u.Port())

	allowed := LocalPolicy(Fixture, port).Client()
	resp, err := allowed.Get(srv.URL + "/health")
	if err != nil || resp.StatusCode != 204 {
		t.Fatalf("allowlisted loopback call failed: %v", err)
	}
	resp.Body.Close()

	denied := LocalPolicy(Fixture).Client()
	if _, err := denied.Get(srv.URL + "/health"); !errors.Is(err, ErrEgressDenied) {
		t.Fatalf("unregistered port reachable: %v", err)
	}
	// A broker order host is unreachable even if someone adds a rule for it in fixture mode.
	p := EgressPolicy{Mode: Fixture, Rules: []Rule{{Host: "api.kite.trade", Method: "POST", PathPrefix: "/orders"}}}
	live, _ := url.Parse("https://api.kite.trade/orders/regular")
	if err := p.Allow("POST", live); !errors.Is(err, ErrEgressDenied) {
		t.Fatalf("fixture mode reached a non-loopback host: %v", err)
	}
	if _, err := p.Client().Post("https://api.kite.trade/orders/regular", "application/json", nil); !errors.Is(err, ErrEgressDenied) {
		t.Fatalf("client reached live host: %v", err)
	}
}
