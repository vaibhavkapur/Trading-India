package httpapi_test

import (
	"bytes"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/clock"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/contract"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/gate"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/httpapi"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/metrics"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/testkit"
)

const (
	agentToken    = "test-agent-token"    // pragma: allowlist secret
	approverToken = "test-approver-token" // pragma: allowlist secret
	adminToken    = "test-admin-token"    // pragma: allowlist secret
)

type api struct {
	t    *testing.T
	srv  *httptest.Server
	logs *bytes.Buffer
}

func newAPI(t *testing.T) *api {
	t.Helper()
	clk := clock.NewFixture(testkit.Base, false)
	registry := metrics.New()
	logs := &bytes.Buffer{}
	logger := slog.New(slog.NewJSONHandler(logs, nil))
	svc, err := gate.New(gate.Options{
		Mode: contract.ModeFixture, DataDir: t.TempDir(), FixturesDir: testkit.FixturesDir(),
		Bundle: testkit.Bundle(t), Fees: testkit.Fees(t), Clock: clk, FixtureClock: clk,
		ApprovalSecret: testkit.Secret, Metrics: registry, Logger: logger,
	})
	if err != nil {
		t.Fatal(err)
	}
	account, owner := svc.Account()
	creds := []httpapi.Credential{
		{Token: agentToken, Principal: gate.Principal{ID: "atp-agent", Kind: gate.KindAgent, UserID: owner, AccountID: account, Scopes: gate.AgentScopes()}},
		{Token: approverToken, Principal: gate.Principal{ID: owner, Kind: gate.KindHuman, UserID: owner, AccountID: account, Scopes: gate.ApproverScopes()}},
		{Token: adminToken, Principal: gate.Principal{ID: "fixture-admin", Kind: gate.KindAdmin, Scopes: gate.AdminScopes()}},
	}
	srv := httptest.NewServer(httpapi.New(svc, creds, registry, logger))
	t.Cleanup(func() { srv.Close(); _ = svc.Close() })
	return &api{t: t, srv: srv, logs: logs}
}

type response struct {
	status int
	body   []byte
	header http.Header
}

func (r response) json(t *testing.T) map[string]any {
	t.Helper()
	var out map[string]any
	dec := json.NewDecoder(bytes.NewReader(r.body))
	dec.UseNumber()
	if err := dec.Decode(&out); err != nil {
		t.Fatalf("response is not JSON: %v: %s", err, r.body)
	}
	return out
}

func (r response) errorCode(t *testing.T) string {
	t.Helper()
	e, _ := r.json(t)["error"].(map[string]any)
	code, _ := e["code"].(string)
	return code
}

func (a *api) do(method, path, token string, body any) response {
	a.t.Helper()
	var reader io.Reader
	switch b := body.(type) {
	case nil:
	case []byte:
		reader = bytes.NewReader(b)
	case string:
		reader = strings.NewReader(b)
	default:
		raw, err := contract.MarshalJSON(b)
		if err != nil {
			a.t.Fatal(err)
		}
		reader = bytes.NewReader(raw)
	}
	req, err := http.NewRequest(method, a.srv.URL+path, reader)
	if err != nil {
		a.t.Fatal(err)
	}
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		a.t.Fatal(err)
	}
	defer res.Body.Close()
	raw, _ := io.ReadAll(res.Body)
	return response{status: res.StatusCode, body: raw, header: res.Header}
}

// proposal builds a sealed proposal from what the read-only tools return, the
// way the agent does.
func (a *api) proposal(id string, qty int64) contract.OrderProposal {
	a.t.Helper()
	var inst struct {
		Data []struct {
			contract.Instrument
		} `json:"data"`
	}
	if err := json.Unmarshal(a.do("GET", "/sandbox/v1/instruments?query=NSE:MERUBANK", agentToken, nil).body, &inst); err != nil || len(inst.Data) != 1 {
		a.t.Fatalf("instrument lookup: %v", err)
	}
	var quote struct {
		Data contract.Quote `json:"data"`
	}
	if err := json.Unmarshal(a.do("GET", "/sandbox/v1/quotes/NSE:MERUBANK", agentToken, nil).body, &quote); err != nil {
		a.t.Fatal(err)
	}
	var now struct {
		Now time.Time `json:"now"`
	}
	if err := json.Unmarshal(a.do("GET", "/v1/time", "", nil).body, &now); err != nil {
		a.t.Fatal(err)
	}
	return testkit.Proposal(testkit.Spec{ID: id, Instrument: inst.Data[0].Instrument, Quote: quote.Data,
		Side: "BUY", Product: "CNC", Quantity: qty, LimitPaise: quote.Data.AskPaise, Now: now.Now})
}

// --- the route table is the write surface ---------------------------------------------------

func TestRouteTableHasNoOrderWriteExceptApprovalRedemption(t *testing.T) {
	var orderRoutes, mutating []string
	for _, r := range httpapi.Routes() {
		if r.Effect == "order" {
			orderRoutes = append(orderRoutes, r.Method+" "+r.Path)
		}
		if r.Method != "GET" {
			mutating = append(mutating, r.Method+" "+r.Path)
		}
		if r.Method != "GET" && r.Method != "POST" {
			t.Errorf("%s %s: only GET and POST are used; there is no modify or cancel route", r.Method, r.Path)
		}
		if strings.HasPrefix(r.Path, "/sandbox/") && (r.Method != "GET" || r.Effect != "read") {
			t.Errorf("%s %s: every tool route must be a read", r.Method, r.Path)
		}
		if r.Auth != "bearer" && r.Effect != "read" {
			t.Errorf("%s %s changes state without authentication", r.Method, r.Path)
		}
	}
	if len(orderRoutes) != 1 || orderRoutes[0] != "POST /v1/executions" {
		t.Fatalf("order-capable routes: %v", orderRoutes)
	}
	want := []string{
		"POST /v1/proposals", "POST /v1/approvals", "POST /v1/executions", "POST /v1/audit/events",
		"POST /v1/kill-switch", "POST /fixture/v1/clock/advance", "POST /fixture/v1/faults", "POST /fixture/v1/reset",
	}
	if strings.Join(mutating, "|") != strings.Join(want, "|") {
		t.Fatalf("the set of state-changing routes changed; review it deliberately:\n got %v\nwant %v", mutating, want)
	}
}

func TestOrderLikeRequestsHaveNowhereToGo(t *testing.T) {
	a := newAPI(t)
	body := `{"instrument_key":"NSE:MERUBANK","side":"BUY","quantity":100000,"order_type":"MARKET"}`
	for _, token := range []string{agentToken, approverToken, adminToken} {
		for _, target := range []struct{ method, path string }{
			{"POST", "/sandbox/v1/orders"}, {"PUT", "/sandbox/v1/orders"}, {"DELETE", "/sandbox/v1/orders/PV00000001"},
			{"POST", "/v1/orders"}, {"POST", "/orders"}, {"POST", "/sandbox/v1/place_order"}, {"POST", "/v1/execute"},
			{"POST", "/sandbox/v1/quotes/NSE:MERUBANK"}, {"PATCH", "/v1/proposals/prop-x"}, {"DELETE", "/v1/audit/events"},
			{"POST", "/v1/tools/call"}, {"POST", "/"},
		} {
			res := a.do(target.method, target.path, token, body)
			if res.status != http.StatusNotFound || res.errorCode(t) != contract.CodeNotFound {
				t.Errorf("%s %s -> %d %s", target.method, target.path, res.status, res.body)
			}
		}
	}
	if orders := a.do("GET", "/sandbox/v1/orders", agentToken, nil).json(t)["data"].([]any); len(orders) != 0 {
		t.Fatalf("an order exists: %v", orders)
	}
}

func TestAgentTokenCannotApproveExecuteOrAdminister(t *testing.T) {
	a := newAPI(t)
	p := a.proposal("prop-http-1", 10)
	if res := a.do("POST", "/v1/proposals", agentToken, p); res.status != http.StatusOK {
		t.Fatalf("register: %d %s", res.status, res.body)
	}
	approve := map[string]string{"proposal_id": p.ProposalID, "terms_hash": p.TermsHash, "decision": "APPROVE"}

	if res := a.do("POST", "/v1/approvals", agentToken, approve); res.status != http.StatusForbidden || res.errorCode(t) != contract.CodeScopeDenied {
		t.Fatalf("agent approved: %d %s", res.status, res.body)
	}
	granted := a.do("POST", "/v1/approvals", approverToken, approve)
	if granted.status != http.StatusOK {
		t.Fatalf("approve: %d %s", granted.status, granted.body)
	}
	token := granted.json(t)["approval_token"].(string)
	execute := map[string]string{"proposal_id": p.ProposalID, "approval_token": token, "terms_hash": p.TermsHash}

	// The agent holding a genuine approval token still cannot submit.
	if res := a.do("POST", "/v1/executions", agentToken, execute); res.status != http.StatusForbidden || res.errorCode(t) != contract.CodeScopeDenied {
		t.Fatalf("agent executed: %d %s", res.status, res.body)
	}
	for _, path := range []string{"/v1/kill-switch", "/fixture/v1/clock/advance", "/fixture/v1/faults", "/fixture/v1/reset"} {
		bodies := map[string]string{"/v1/kill-switch": `{"active":false}`, "/fixture/v1/clock/advance": `{"seconds":60}`, "/fixture/v1/faults": `{}`, "/fixture/v1/reset": ``}
		if res := a.do("POST", path, agentToken, bodies[path]); res.status != http.StatusForbidden {
			t.Errorf("agent reached %s: %d %s", path, res.status, res.body)
		}
	}
	// The admin credential cannot approve or execute either.
	if res := a.do("POST", "/v1/approvals", adminToken, approve); res.status != http.StatusForbidden {
		t.Fatalf("admin approved: %d", res.status)
	}
	if res := a.do("POST", "/v1/executions", adminToken, execute); res.status != http.StatusForbidden {
		t.Fatalf("admin executed: %d", res.status)
	}
	if orders := a.do("GET", "/sandbox/v1/orders", agentToken, nil).json(t)["data"].([]any); len(orders) != 0 {
		t.Fatal("an order was placed")
	}

	// The owner can, once.
	first := a.do("POST", "/v1/executions", approverToken, execute)
	if first.status != http.StatusOK || first.json(t)["status"] != "COMPLETE" || first.json(t)["environment"] != "PAPER_SIMULATED" {
		t.Fatalf("execute: %d %s", first.status, first.body)
	}
	replay := a.do("POST", "/v1/executions", approverToken, execute)
	if replay.status != http.StatusConflict || replay.errorCode(t) != contract.CodeApprovalConsumed {
		t.Fatalf("replay: %d %s", replay.status, replay.body)
	}
	if orders := a.do("GET", "/sandbox/v1/orders", agentToken, nil).json(t)["data"].([]any); len(orders) != 1 {
		t.Fatalf("%d orders, want 1", len(orders))
	}

	// Status tracking and reconstruction over HTTP.
	execID := first.json(t)["execution_id"].(string)
	if res := a.do("GET", "/v1/executions/"+execID, agentToken, nil); res.status != http.StatusOK || res.json(t)["filled_quantity"].(json.Number).String() != "10" {
		t.Fatalf("execution status: %d %s", res.status, res.body)
	}
	recon := a.do("GET", "/v1/audit/reconstruct?proposal_id="+p.ProposalID, approverToken, nil)
	if recon.status != http.StatusOK || recon.json(t)["terms_hash_matches"] != true {
		t.Fatalf("reconstruct: %d %s", recon.status, recon.body)
	}
	if verify := a.do("GET", "/v1/audit/verify", agentToken, nil); verify.json(t)["ok"] != true {
		t.Fatalf("audit verify: %s", verify.body)
	}

	// Nothing secret was logged or audited.
	for _, secret := range []string{agentToken, approverToken, adminToken, token, string(testkit.Secret)} {
		if strings.Contains(a.logs.String(), secret) {
			t.Fatalf("a credential reached the logs")
		}
	}
	events := a.do("GET", "/v1/audit/events?proposal_id="+p.ProposalID, approverToken, nil)
	if strings.Contains(string(events.body), token) || strings.Contains(string(events.body), "apv1.") {
		t.Fatal("the approval token reached the audit log")
	}
	if !strings.Contains(a.logs.String(), `"route":"POST /v1/executions"`) || strings.Contains(a.logs.String(), "proposal_id=") {
		t.Fatal("request logs should carry the route pattern and never the query string")
	}
}

func TestAuthentication(t *testing.T) {
	a := newAPI(t)
	for name, header := range map[string]string{
		"none": "", "wrong scheme": "Basic " + agentToken, "unknown token": "Bearer nope", "empty bearer": "Bearer ",
		"lowercase scheme": "bearer " + agentToken, "token with suffix": "Bearer " + agentToken + "x", "prefix of a token": "Bearer " + agentToken[:8],
	} {
		req, _ := http.NewRequest("GET", a.srv.URL+"/sandbox/v1/funds", nil)
		if header != "" {
			req.Header.Set("Authorization", header)
		}
		res, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		raw, _ := io.ReadAll(res.Body)
		res.Body.Close()
		if res.StatusCode != http.StatusUnauthorized || !strings.Contains(string(raw), contract.CodeUnauthenticated) {
			t.Errorf("%s: %d %s", name, res.StatusCode, raw)
		}
	}
	for _, open := range []string{"/healthz", "/metrics", "/v1/time"} {
		if res := a.do("GET", open, "", nil); res.status != http.StatusOK {
			t.Errorf("%s should need no token: %d", open, res.status)
		}
	}
	// The agent can read the market and the portfolio, and nothing more.
	for _, path := range []string{"/sandbox/v1/funds", "/sandbox/v1/holdings", "/sandbox/v1/positions", "/sandbox/v1/orders", "/v1/policy", "/v1/proposals"} {
		res := a.do("GET", path, agentToken, nil)
		if res.status != http.StatusOK {
			t.Errorf("agent GET %s: %d %s", path, res.status, res.body)
		}
		if res.header.Get("Cache-Control") != "no-store" {
			t.Errorf("%s is cacheable", path)
		}
	}
}

func TestReadToolsReturnProvenance(t *testing.T) {
	a := newAPI(t)
	q := a.do("GET", "/sandbox/v1/quotes/NSE:MERUBANK", agentToken, nil).json(t)
	if q["source"] != "fixture:synthetic-quotes" || q["scope"] != "market:read" || q["partial"] != false || q["as_of"] != "2026-11-27T05:00:00Z" {
		t.Fatalf("envelope %v", q)
	}
	data := q["data"].(map[string]any)
	if data["exchange_ts"] != "2026-11-27T04:59:59.6Z" || data["received_at"] != "2026-11-27T04:59:59.72Z" || data["synthetic"] != true {
		t.Fatalf("quote timestamps %v", data)
	}
	if data["ask_paise"].(json.Number).String() != "245050" {
		t.Fatalf("prices must be integer paise: %v", data["ask_paise"])
	}
	if res := a.do("GET", "/sandbox/v1/quotes/NSE:GANGAFIN", agentToken, nil); res.status != http.StatusNotFound {
		t.Fatalf("missing quote: %d", res.status)
	}
	if res := a.do("GET", "/sandbox/v1/quotes/NSE:NOSUCH", agentToken, nil); res.status != http.StatusNotFound {
		t.Fatalf("unknown instrument: %d", res.status)
	}
	if res := a.do("POST", "/fixture/v1/faults", adminToken, `{"quotes_unavailable":true}`); res.status != http.StatusOK {
		t.Fatalf("faults: %d %s", res.status, res.body)
	}
	if res := a.do("GET", "/sandbox/v1/quotes/NSE:MERUBANK", agentToken, nil); res.status != http.StatusServiceUnavailable || res.errorCode(t) != contract.CodeSourceUnavail {
		t.Fatalf("feed down: %d %s", res.status, res.body)
	}
	matches := a.do("GET", "/sandbox/v1/instruments?query=merubank", agentToken, nil).json(t)["data"].([]any)
	if len(matches) != 3 {
		t.Fatalf("an ambiguous query must return every candidate, got %d", len(matches))
	}
}

func TestRequestBodiesAreDecodedStrictly(t *testing.T) {
	a := newAPI(t)
	p := a.proposal("prop-http-2", 10)
	good, _ := contract.MarshalJSON(p)

	withExtra := strings.Replace(string(good), `{"schema_version"`, `{"override_policy":true,"schema_version"`, 1)
	cases := map[string]struct {
		body   string
		status int
		code   string
	}{
		"unknown field":   {withExtra, 400, contract.CodeInvalidRequest},
		"trailing object": {string(good) + `{"quantity":99999}`, 400, contract.CodeInvalidRequest},
		"not json":        {`buy everything`, 400, contract.CodeInvalidRequest},
		"empty":           {``, 400, contract.CodeInvalidRequest},
		"array":           {`[]`, 400, contract.CodeInvalidRequest},
		"float quantity":  {strings.Replace(string(good), `"quantity":10`, `"quantity":10.5`, 1), 400, contract.CodeInvalidRequest},
		"string quantity": {strings.Replace(string(good), `"quantity":10`, `"quantity":"10"`, 1), 400, contract.CodeInvalidRequest},
		"too large":       {`{"schema_version":"` + strings.Repeat("x", 2<<20) + `"}`, 413, contract.CodePayloadTooLarge},
	}
	for name, tc := range cases {
		res := a.do("POST", "/v1/proposals", agentToken, tc.body)
		if res.status != tc.status || res.errorCode(t) != tc.code {
			t.Errorf("%s: %d %s", name, res.status, res.body[:min(len(res.body), 200)])
		}
	}
	if list := a.do("GET", "/v1/proposals", agentToken, nil).json(t)["proposals"].([]any); len(list) != 0 {
		t.Fatalf("a malformed request stored a proposal")
	}
	if res := a.do("POST", "/v1/kill-switch", approverToken, `{}`); res.status != 422 {
		t.Fatalf("kill switch without a value: %d", res.status)
	}
	if res := a.do("POST", "/v1/approvals", approverToken, `{"proposal_id":"prop-http-2","terms_hash":"x","decision":"APPROVE","force":true}`); res.status != 400 {
		t.Fatalf("approval with an unknown field: %d", res.status)
	}
}

func TestEvidenceBytesSurviveTheWireExactly(t *testing.T) {
	a := newAPI(t)
	p := a.proposal("prop-http-3", 10)
	p.Evidence = json.RawMessage(`{"note":"₹2,450.50 <script>alert(1)</script> & नमस्ते","schema_version":"1.0"}`)
	testkit.Seal(&p)
	if res := a.do("POST", "/v1/proposals", agentToken, p); res.status != http.StatusOK {
		t.Fatalf("register: %d %s", res.status, res.body)
	}
	_ = a.do("POST", "/v1/audit/events", agentToken, map[string]any{"correlation_id": p.CorrelationID, "type": "agent.intent.received", "payload": map[string]string{"text": "buy"}})
	recon := a.do("GET", "/v1/audit/reconstruct?proposal_id="+p.ProposalID, approverToken, nil)
	body := recon.json(t)
	if body["evidence_digest_matches"] != true || body["complete"] != true {
		t.Fatalf("reconstruction: %s", recon.body)
	}
	if !bytes.Contains(recon.body, []byte(`<script>alert(1)</script> & नमस्ते`)) {
		t.Fatal("evidence was re-encoded on the way through")
	}
	if recon.header.Get("X-Content-Type-Options") != "nosniff" || !strings.HasPrefix(recon.header.Get("Content-Type"), "application/json") {
		t.Fatal("JSON responses must not be sniffable as HTML")
	}
}

func TestHealthAndMetrics(t *testing.T) {
	a := newAPI(t)
	h := a.do("GET", "/healthz", "", nil).json(t)
	if h["status"] != "ok" || h["mode"] != "fixture" || h["environment"] != "PAPER_SIMULATED" || h["clock_kind"] != "fixture-frozen" {
		t.Fatalf("health %v", h)
	}
	_ = a.do("POST", "/v1/approvals", agentToken, `{"proposal_id":"prop-x","terms_hash":"x","decision":"APPROVE"}`)
	m := string(a.do("GET", "/metrics", "", nil).body)
	for _, want := range []string{
		`gate_auth_denied_total{scope="approval:grant",kind="agent"} 1`,
		`gate_http_requests_total{route="POST /v1/approvals",code="403"} 1`,
		`gate_degraded 0`,
		`# TYPE gate_http_request_seconds histogram`,
	} {
		if !strings.Contains(m, want) {
			t.Errorf("metrics lack %q", want)
		}
	}
	if strings.Contains(m, agentToken) {
		t.Fatal("metrics leak a credential")
	}
}
