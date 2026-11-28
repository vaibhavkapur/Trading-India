package brokers_test

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/testkit"
)

func cred(b domain.BrokerID) brokers.Credential {
	a, _ := brokers.Get(b)
	c := brokers.Credential{}
	for _, f := range a.Profile().CredentialFields {
		c[f] = brokers.Secret("T-" + f)
	}
	return c
}

func build(t *testing.T, b domain.BrokerID, op domain.Operation) *http.Request {
	t.Helper()
	a, err := brokers.Get(b)
	if err != nil {
		t.Fatal(err)
	}
	req, err := a.BuildRequest(context.Background(), "https://host.invalid", op, testkit.Instrument(), cred(b))
	if err != nil {
		t.Fatal(err)
	}
	return req
}

// The request shapes follow each broker's documentation (see
// docs/assumptions.md); the Dhan shapes are recalled, not verified.
func TestRequestShapes(t *testing.T) {
	cases := []struct {
		b       domain.BrokerID
		op      domain.Operation
		method  string
		url     string
		headers map[string]string
		body    string
	}{
		{domain.Zerodha, domain.OpQuoteFull, "GET", "https://host.invalid/quote?i=NSE%3ASYNTHA",
			map[string]string{"X-Kite-Version": "3", "Authorization": "token T-api_key:T-access_token"}, ""},
		{domain.Zerodha, domain.OpQuoteLTP, "GET", "https://host.invalid/quote/ltp?i=NSE%3ASYNTHA",
			map[string]string{"X-Kite-Version": "3", "Authorization": "token T-api_key:T-access_token"}, ""},
		{domain.Upstox, domain.OpQuoteFull, "GET", "https://host.invalid/v2/market-quote/quotes?instrument_key=NSE_EQ%7CINE000S01011",
			map[string]string{"Accept": "application/json", "Authorization": "Bearer T-access_token"}, ""},
		{domain.Upstox, domain.OpQuoteLTP, "GET", "https://host.invalid/v2/market-quote/ltp?instrument_key=NSE_EQ%7CINE000S01011",
			map[string]string{"Authorization": "Bearer T-access_token"}, ""},
		{domain.Groww, domain.OpQuoteFull, "GET", "https://host.invalid/v1/live-data/quote?exchange=NSE&segment=CASH&trading_symbol=SYNTHA",
			map[string]string{"Authorization": "Bearer T-access_token", "X-API-VERSION": "1.0"}, ""},
		{domain.Groww, domain.OpQuoteLTP, "GET", "https://host.invalid/v1/live-data/ltp?exchange_symbols=NSE_SYNTHA&segment=CASH",
			map[string]string{"Authorization": "Bearer T-access_token", "X-API-VERSION": "1.0"}, ""},
		{domain.Dhan, domain.OpQuoteFull, "POST", "https://host.invalid/v2/marketfeed/quote",
			map[string]string{"access-token": "T-access_token", "client-id": "T-client_id", "Content-Type": "application/json"}, `{"NSE_EQ":[900001]}`},
		{domain.Dhan, domain.OpQuoteLTP, "POST", "https://host.invalid/v2/marketfeed/ltp",
			map[string]string{"access-token": "T-access_token", "client-id": "T-client_id"}, `{"NSE_EQ":[900001]}`},
	}
	for _, tc := range cases {
		t.Run(fmt.Sprintf("%s/%s", tc.b, tc.op), func(t *testing.T) {
			req := build(t, tc.b, tc.op)
			if req.Method != tc.method || req.URL.String() != tc.url {
				t.Fatalf("got %s %s\nwant %s %s", req.Method, req.URL, tc.method, tc.url)
			}
			for k, v := range tc.headers {
				if got := req.Header.Get(k); got != v {
					t.Errorf("header %s = %q, want %q", k, got, v)
				}
			}
			var body string
			if req.Body != nil {
				raw, _ := io.ReadAll(req.Body)
				body = string(raw)
			}
			if body != tc.body {
				t.Errorf("body %q, want %q", body, tc.body)
			}
			// Every request an adapter builds is one of its declared
			// read endpoints, which is what the guard allowlists.
			a, _ := brokers.Get(tc.b)
			ep, err := a.Profile().Endpoint(tc.op)
			if err != nil || ep.Method != req.Method || ep.Path != req.URL.Path {
				t.Errorf("request does not match the declared endpoint %v", ep)
			}
		})
	}
}

func TestBuildRequestRejectsWhatItCannotServe(t *testing.T) {
	a, _ := brokers.Get(domain.Zerodha)
	ctx := context.Background()
	if _, err := a.BuildRequest(ctx, "https://h.invalid", domain.OpWSTicks, testkit.Instrument(), cred(domain.Zerodha)); domain.CodeOf(err) != domain.CodeUnsupportedCapability {
		t.Errorf("stream operation: %v", err)
	}
	if _, err := a.BuildRequest(ctx, "https://h.invalid", domain.OpQuoteFull, testkit.Instrument(), brokers.Credential{"api_key": "k"}); domain.CodeOf(err) != domain.CodePermissionDenied {
		t.Errorf("missing credential field: %v", err)
	}
	inst := testkit.Instrument()
	delete(inst.BrokerKeys, domain.Zerodha)
	if _, err := a.BuildRequest(ctx, "https://h.invalid", domain.OpQuoteFull, inst, cred(domain.Zerodha)); domain.CodeOf(err) != domain.CodeMissingCapability {
		t.Errorf("missing instrument keys: %v", err)
	}
}

// Bodies below are hand-written in the documented shapes with made-up
// values; none is a captured broker response.
func TestParse(t *testing.T) {
	ist := func(s string) time.Time {
		v, err := time.ParseInLocation("2006-01-02 15:04:05", s, domain.IST)
		if err != nil {
			t.Fatal(err)
		}
		return v
	}
	utc := func(s string) time.Time {
		v, err := time.Parse(time.RFC3339Nano, s)
		if err != nil {
			t.Fatal(err)
		}
		return v
	}
	ts := func(v time.Time) *time.Time { return &v }
	cases := []struct {
		name    string
		b       domain.BrokerID
		op      domain.Operation
		code    int
		header  http.Header
		body    string
		status  domain.Status
		source  *time.Time
		invalid bool
		broker  string
		retry   time.Duration
	}{
		// Zerodha.
		{name: "kite full", b: domain.Zerodha, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"success","data":{"NSE:SYNTHA":{"instrument_token":900001,"timestamp":"2026-11-27 10:15:07","last_price":101.5}}}`,
			status: domain.StatusOK, source: ts(ist("2026-11-27 10:15:07"))},
		{name: "kite ltp has no timestamp", b: domain.Zerodha, op: domain.OpQuoteLTP, code: 200,
			body:   `{"status":"success","data":{"NSE:SYNTHA":{"instrument_token":900001,"last_price":101.5}}}`,
			status: domain.StatusOK},
		{name: "kite full without timestamp", b: domain.Zerodha, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"success","data":{"NSE:SYNTHA":{"instrument_token":900001,"last_price":101.5}}}`,
			status: domain.StatusOK},
		{name: "kite unparseable timestamp", b: domain.Zerodha, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"success","data":{"NSE:SYNTHA":{"timestamp":"yesterday"}}}`,
			status: domain.StatusOK, invalid: true},
		{name: "kite sentinel timestamp", b: domain.Zerodha, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"success","data":{"NSE:SYNTHA":{"timestamp":"1970-01-01 05:30:00"}}}`,
			status: domain.StatusOK, invalid: true},
		{name: "kite key absent", b: domain.Zerodha, op: domain.OpQuoteFull, code: 200,
			body: `{"status":"success","data":{}}`, status: domain.StatusNoData},
		{name: "kite expired token", b: domain.Zerodha, op: domain.OpQuoteFull, code: 403,
			body:   `{"status":"error","message":"Incorrect api_key or access_token.","error_type":"TokenException"}`,
			status: domain.StatusAuthError, broker: "TokenException"},
		{name: "kite no permission", b: domain.Zerodha, op: domain.OpQuoteFull, code: 403,
			body:   `{"status":"error","message":"Insufficient permission.","error_type":"PermissionException"}`,
			status: domain.StatusPermissionDenied, broker: "PermissionException"},
		{name: "kite 429", b: domain.Zerodha, op: domain.OpQuoteFull, code: 429, header: http.Header{"Retry-After": {"7"}},
			body:   `{"status":"error","message":"Too many requests","error_type":"NetworkException"}`,
			status: domain.StatusRateLimited, broker: "NetworkException", retry: 7 * time.Second},
		{name: "kite html error page", b: domain.Zerodha, op: domain.OpQuoteFull, code: 200,
			body: `<html>gateway</html>`, status: domain.StatusMalformedResponse},
		{name: "kite 502", b: domain.Zerodha, op: domain.OpQuoteFull, code: 502, body: `bad gateway`, status: domain.StatusServerError},

		// Upstox.
		{name: "upstox full", b: domain.Upstox, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"success","data":{"NSE_EQ:SYNTHA":{"instrument_token":"NSE_EQ|INE000S01011","timestamp":"2026-11-27T10:15:07.123+05:30","last_price":101.5}}}`,
			status: domain.StatusOK, source: ts(utc("2026-11-27T04:45:07.123Z"))},
		{name: "upstox other instrument only", b: domain.Upstox, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"success","data":{"NSE_EQ:OTHER":{"instrument_token":"NSE_EQ|INE000X00000","timestamp":"2026-11-27T10:15:07.123+05:30"}}}`,
			status: domain.StatusNoData},
		{name: "upstox 429", b: domain.Upstox, op: domain.OpQuoteFull, code: 429,
			body:   `{"status":"error","errors":[{"errorCode":"UDAPI10005","message":"Too Many Request Sent"}]}`,
			status: domain.StatusRateLimited, broker: "UDAPI10005"},
		{name: "upstox 401", b: domain.Upstox, op: domain.OpQuoteFull, code: 401,
			body:   `{"status":"error","errors":[{"errorCode":"UDAPI100050","message":"Invalid token used to access API"}]}`,
			status: domain.StatusAuthError, broker: "UDAPI100050"},

		// Groww.
		{name: "groww full", b: domain.Groww, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"SUCCESS","payload":{"last_price":101.5,"last_trade_time":1795754707123}}`,
			status: domain.StatusOK, source: ts(time.UnixMilli(1795754707123).UTC())},
		{name: "groww full without trade time", b: domain.Groww, op: domain.OpQuoteFull, code: 200,
			body: `{"status":"SUCCESS","payload":{"last_price":101.5}}`, status: domain.StatusOK},
		{name: "groww zero trade time", b: domain.Groww, op: domain.OpQuoteFull, code: 200,
			body: `{"status":"SUCCESS","payload":{"last_trade_time":0}}`, status: domain.StatusOK, invalid: true},
		{name: "groww ltp", b: domain.Groww, op: domain.OpQuoteLTP, code: 200,
			body: `{"status":"SUCCESS","payload":{"NSE_SYNTHA":101.5}}`, status: domain.StatusOK},
		{name: "groww ltp other symbol", b: domain.Groww, op: domain.OpQuoteLTP, code: 200,
			body: `{"status":"SUCCESS","payload":{"NSE_OTHER":7}}`, status: domain.StatusNoData},
		{name: "groww 401 stays an auth error", b: domain.Groww, op: domain.OpQuoteFull, code: 401,
			body:   `{"status":"FAILURE","error":{"code":"GA005","message":"User not authorised to perform this operation"}}`,
			status: domain.StatusAuthError, broker: "GA005"},
		{name: "groww 403 is an entitlement problem", b: domain.Groww, op: domain.OpQuoteFull, code: 403,
			body:   `{"status":"FAILURE","error":{"code":"GA005","message":"User not authorised to perform this operation"}}`,
			status: domain.StatusPermissionDenied, broker: "GA005"},
		{name: "groww failure inside a 200", b: domain.Groww, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"FAILURE","error":{"code":"GA004","message":"Requested entity does not exist"}}`,
			status: domain.StatusNoData, broker: "GA004"},
		{name: "groww 429", b: domain.Groww, op: domain.OpQuoteFull, code: 429, body: `{}`, status: domain.StatusRateLimited},

		// Dhan (unverified shapes).
		{name: "dhan full", b: domain.Dhan, op: domain.OpQuoteFull, code: 200,
			body:   `{"status":"success","data":{"NSE_EQ":{"900001":{"last_price":101.5,"last_trade_time":"27/11/2026 10:15:07"}}}}`,
			status: domain.StatusOK, source: ts(ist("2026-11-27 10:15:07"))},
		{name: "dhan absent", b: domain.Dhan, op: domain.OpQuoteFull, code: 200,
			body: `{"status":"success","data":{"NSE_EQ":{}}}`, status: domain.StatusNoData},
		{name: "dhan rate limit code", b: domain.Dhan, op: domain.OpQuoteFull, code: 429,
			body: `{"errorType":"Rate_Limit","errorCode":"DH-904"}`, status: domain.StatusRateLimited, broker: "DH-904"},
		{name: "dhan token code", b: domain.Dhan, op: domain.OpQuoteFull, code: 401,
			body: `{"errorType":"Invalid_Authentication","errorCode":"DH-901"}`, status: domain.StatusAuthError, broker: "DH-901"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			a, _ := brokers.Get(tc.b)
			h := tc.header
			if h == nil {
				h = http.Header{}
			}
			p := a.Parse(tc.op, testkit.Instrument(), tc.code, h, []byte(tc.body))
			if p.Status != tc.status {
				t.Errorf("status %s, want %s", p.Status, tc.status)
			}
			switch {
			case tc.source == nil && p.SourceTs != nil:
				t.Errorf("source timestamp %s invented; the response carried none", p.SourceTs)
			case tc.source != nil && (p.SourceTs == nil || !p.SourceTs.Equal(*tc.source)):
				t.Errorf("source timestamp %v, want %s", p.SourceTs, tc.source)
			}
			if p.SourceTsInvalid != tc.invalid {
				t.Errorf("invalid=%v, want %v", p.SourceTsInvalid, tc.invalid)
			}
			if p.BrokerCode != tc.broker {
				t.Errorf("broker code %q, want %q", p.BrokerCode, tc.broker)
			}
			if p.RetryAfter != tc.retry {
				t.Errorf("retry-after %s, want %s", p.RetryAfter, tc.retry)
			}
		})
	}
}

func TestClassifyHTTPKeepsRateLimitAndAuthApart(t *testing.T) {
	want := map[int]domain.Status{
		200: domain.StatusOK, 204: domain.StatusOK, 400: domain.StatusClientError, 401: domain.StatusAuthError,
		403: domain.StatusPermissionDenied, 404: domain.StatusClientError, 429: domain.StatusRateLimited,
		500: domain.StatusServerError, 503: domain.StatusServerError, 302: domain.StatusMalformedResponse,
	}
	for code, st := range want {
		if got := brokers.ClassifyHTTP(code); got != st {
			t.Errorf("HTTP %d -> %s, want %s", code, got, st)
		}
	}
}

func TestRetryAfter(t *testing.T) {
	for in, want := range map[string]time.Duration{
		"": 0, "5": 5 * time.Second, "0.5": 500 * time.Millisecond, "-3": 0, "abc": 0,
		"Wed, 21 Oct 2026 07:28:00 GMT": 0, "99999": 5 * time.Minute,
	} {
		if got := brokers.RetryAfter(http.Header{"Retry-After": {in}}); got != want {
			t.Errorf("Retry-After %q -> %s, want %s", in, got, want)
		}
	}
}

func TestSecretNeverPrintsItself(t *testing.T) {
	s := brokers.Secret("hunter2-do-not-print")
	c := brokers.Credential{"access_token": s}
	var logged strings.Builder
	slog.New(slog.NewJSONHandler(&logged, nil)).Info("x", "cred", c, "tok", s)
	raw, err := json.Marshal(c)
	if err != nil {
		t.Fatal(err)
	}
	for name, out := range map[string]string{
		//lint:ignore S1025 the %s verb is what is under test
		"%v": fmt.Sprintf("%v", s), "%s": fmt.Sprintf("%s", s), "%+v": fmt.Sprintf("%+v", c), "%#v": fmt.Sprintf("%#v", s),
		"%q": fmt.Sprintf("%q", s), "json": string(raw), "slog": logged.String(),
	} {
		if strings.Contains(out, "hunter2") {
			t.Errorf("%s leaked the secret: %s", name, out)
		}
	}
	if s.Reveal() != "hunter2-do-not-print" {
		t.Error("Reveal must return the value")
	}
}

func TestCapabilityMatrix(t *testing.T) {
	m := brokers.Matrix()
	if m.SchemaVersion != domain.SchemaCapabilityMatrix || m.DocsCheckedOn != brokers.DocsCheckedOn || len(m.Brokers) != 4 {
		t.Fatalf("matrix header %+v", m)
	}
	for _, b := range m.Brokers {
		if !strings.HasPrefix(b.LiveBaseURL, "https://") {
			t.Errorf("%s: live host must be HTTPS", b.Broker)
		}
		for _, op := range b.Operations {
			if !op.Fixture {
				t.Errorf("%s/%s must be available in fixture mode", b.Broker, op.Operation)
			}
			err := brokers.CheckLive(b.Profile, op.Operation)
			switch {
			case op.Operation.IsStream():
				// No live websocket decoder exists for any broker.
				if op.LiveReadOnly || domain.CodeOf(err) != domain.CodeUnsupportedCapability {
					t.Errorf("%s: live stream must be unsupported, got %v", b.Broker, err)
				}
			case b.Broker == domain.Dhan:
				// The Dhan documentation could not be retrieved.
				if op.LiveReadOnly || domain.CodeOf(err) != domain.CodeUnverifiedCapability {
					t.Errorf("dhan/%s: must be refused as unverified, got %v", op.Operation, err)
				}
			default:
				if !op.LiveReadOnly || err != nil {
					t.Errorf("%s/%s: verified read endpoint should be allowed live, got %v", b.Broker, op.Operation, err)
				}
				if v := op.Verification; v == nil || v.CheckedOn == "" || !strings.HasPrefix(v.SourceURL, "https://") {
					t.Errorf("%s/%s: a verified endpoint needs a date and a source URL", b.Broker, op.Operation)
				}
			}
		}
		// Nothing an adapter declares may look like a write.
		for _, e := range b.Endpoints {
			for _, word := range []string{"order", "funds", "margin", "position", "holding", "gtt", "payout", "withdraw"} {
				if strings.Contains(strings.ToLower(e.Path), word) {
					t.Errorf("%s declares %s, which is not a market-data read", b.Broker, e)
				}
			}
		}
	}
}
