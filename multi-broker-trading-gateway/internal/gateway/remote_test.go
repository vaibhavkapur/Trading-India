package gateway

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"
)

type transportFunc func(*http.Request) (*http.Response, error)

func (f transportFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func response(status int, body string) *http.Response {
	return &http.Response{StatusCode: status, Body: io.NopCloser(strings.NewReader(body)), Header: http.Header{}}
}
func TestBrokerReadContracts(t *testing.T) {
	cases := map[string]string{"zerodha": `{"status":"success","data":{"exchanges":["NSE"]}}`, "groww": `{"status":"SUCCESS","payload":{"active_segments":["CASH"]}}`, "dhan": `{"dhanClientId":"synthetic","activeSegment":"Equity, Currency"}`, "upstox": `{"status":"success","data":{"exchanges":["NSE_EQ"]}}`}
	for broker, payload := range cases {
		t.Run(broker, func(t *testing.T) {
			cap := Capability{Broker: broker, Mode: "live_read_only", Profile: "remote", Orders: "unsupported"}
			n := 0
			a := newRemote(cap, RemoteConfig{"test-value", "demo"}, transportFunc(func(r *http.Request) (*http.Response, error) {
				n++
				if r.Method != "GET" || r.URL.String() != profiles[broker] {
					t.Fatal(r.Method, r.URL)
				}
				switch broker {
				case "zerodha":
					if r.Header.Get("X-Kite-Version") != "3" || r.Header.Get("Authorization") != "token demo:test-value" {
						t.Fatal("kite auth")
					}
				case "groww":
					if r.Header.Get("X-API-VERSION") != "1.0" {
						t.Fatal("groww version")
					}
					fallthrough
				case "upstox":
					if r.Header.Get("Authorization") != "Bearer test-value" {
						t.Fatal("bearer auth")
					}
				case "dhan":
					if r.Header.Get("access-token") != "test-value" {
						t.Fatal("dhan auth")
					}
				}
				return response(200, payload), nil
			}))
			p, e := a.Profile(context.Background())
			if e != nil || p.Cash == nil || !*p.Cash {
				t.Fatal(p, e)
			}
			if _, e = a.Write(context.Background(), Command{Action: "place"}, Order{}); e != Unsupported || n != 1 {
				t.Fatal(e)
			}
		})
	}
	p, e := parseProfile("groww", []byte(`{"status":"SUCCESS","payload":{}}`))
	if e != nil || p.Cash != nil {
		t.Fatal("missing data coerced")
	}
	if _, e = parseProfile("upstox", []byte(`{"status":"error"}`)); e != Unavailable {
		t.Fatal(e)
	}
}
func TestSandboxContracts(t *testing.T) {
	cap := Capability{Broker: "upstox", Mode: "sandbox", Orders: "sandbox"}
	i := sample()
	for _, action := range []string{"place", "modify", "cancel"} {
		t.Run(action, func(t *testing.T) {
			count := 0
			a := newRemote(cap, RemoteConfig{Token: "synthetic"}, transportFunc(func(r *http.Request) (*http.Response, error) {
				count++
				methods := map[string]string{"place": "POST", "modify": "PUT", "cancel": "DELETE"}
				if r.URL.Host != sandboxHost || r.URL.Path != "/v2/order/"+action || r.Method != methods[action] {
					t.Fatal(r.URL, r.Method)
				}
				if action == "cancel" {
					if r.URL.Query().Get("order_id") != "s123" {
						t.Fatal("missing cancel ID")
					}
				} else {
					var p map[string]json.RawMessage
					if json.NewDecoder(r.Body).Decode(&p) != nil || string(p["price"]) != "123.45" || string(p["quantity"]) != "10" {
						t.Fatal(p)
					}
					if action == "place" && (string(p["instrument_token"]) != `"NSE_EQ|synthetic"` || string(p["product"]) != `"D"`) {
						t.Fatal(p)
					}
					if action == "modify" && string(p["order_id"]) != `"s123"` {
						t.Fatal(p)
					}
				}
				return response(200, `{"status":"success","data":{"order_id":"s123"}}`), nil
			}))
			ack, e := a.Write(context.Background(), Command{Action: action, Intent: i}, Order{ID: "alpha", Token: "NSE_EQ|synthetic", BrokerID: "s123"})
			if e != nil || ack.Report.BrokerID != "s123" || count != 1 {
				t.Fatal(ack, e)
			}
			if action == "cancel" && ack.Report.State != "CANCEL_REQUESTED" {
				t.Fatal(ack)
			}
		})
	}
	a := newRemote(cap, RemoteConfig{Token: "synthetic"}, transportFunc(func(r *http.Request) (*http.Response, error) { t.Fatal("escaped allowlist"); return nil, nil }))
	for _, target := range []string{"https://api.upstox.com/v2/order/place", "https://api-sandbox.upstox.com/v2/order/multi/place", "https://api-sandbox.upstox.com/v2/order/place?x=1"} {
		r, _ := http.NewRequest("POST", target, nil)
		if _, e := a.transport.RoundTrip(r); e != Denied {
			t.Fatal(e)
		}
	}
	if _, e := a.Status(context.Background(), Order{}); e != Unsupported {
		t.Fatal(e)
	}
}
func TestReadRetryAndBreaker(t *testing.T) {
	calls := 0
	cap := Capability{Broker: "upstox", Mode: "live_read_only", Profile: "remote"}
	a := newRemote(cap, RemoteConfig{}, transportFunc(func(*http.Request) (*http.Response, error) { calls++; return response(503, ""), nil }))
	if _, e := a.Profile(context.Background()); e != Unavailable || calls != 2 {
		t.Fatal(calls, e)
	}
	a.next = time.Time{}
	if _, e := a.Profile(context.Background()); e != OpenCircuit || calls != 3 {
		t.Fatal(calls, e)
	}
}
func TestSandboxAmbiguityAndRedirect(t *testing.T) {
	for _, status := range []int{0, 200, 302, 503} {
		n := 0
		a := newRemote(Capability{Broker: "upstox", Mode: "sandbox", Orders: "sandbox"}, RemoteConfig{}, transportFunc(func(*http.Request) (*http.Response, error) {
			n++
			if status == 0 {
				return nil, errors.New("timeout")
			}
			r := response(status, "{}")
			if status == 302 {
				r.Header.Set("Location", "https://api.upstox.com/v2/order/place")
			}
			return r, nil
		}))
		ack, e := a.Write(context.Background(), Command{Action: "place", Intent: sample()}, Order{})
		if e != Unknown || !ack.Ambiguous || n != 1 {
			t.Fatal(status, ack, e, n)
		}
	}
}

func TestSandboxCommandEndToEnd(t *testing.T) {
	// Real service and journals, with only the outbound network replaced.
	j, e := OpenFile(t.TempDir(), "sandbox")
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	catalog := FixtureCatalog()
	catalog.Source = "operator_verified_sandbox"
	catalog.Instruments = catalog.Instruments[:1]
	catalog.Instruments[0].Tokens = map[string]string{"upstox": "NSE_EQ|SYNTHETIC"}
	now := time.Date(2026, 11, 27, 4, 0, 0, 0, time.UTC)
	calls := 0
	opts := Options{Mode: "sandbox", Catalog: catalog, Clock: func() time.Time { return now }, Remote: map[string]RemoteConfig{"upstox": {Token: "synthetic"}}, Transport: transportFunc(func(*http.Request) (*http.Response, error) { calls++; return response(503, ""), nil })}
	s, e := New(j, opts)
	if e != nil {
		t.Fatal(e)
	}
	i := sample()
	ctx := context.Background()
	v, e := s.Place(ctx, i)
	if e != Unknown || v.Order.State != "UNKNOWN" {
		t.Fatal(v, e)
	}
	if _, e = s.Place(ctx, i); e != Unknown || calls != 1 {
		t.Fatal(calls, e)
	}
	if v, e = s.Reconcile(ctx, v.Order.ID); e != Unsupported || v.Order.State != "UNKNOWN" {
		t.Fatal(v, e)
	}
	i.Broker = "dhan"
	i.Client = "other"
	if _, e = s.Place(ctx, i); e != Unsupported || calls != 1 {
		t.Fatal(calls, e)
	}
	if _, e = s.FixtureReport(Report{}); e != Unsupported {
		t.Fatal(e)
	}
}
