package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/gorilla/websocket"
)

func TestHTTPContract(t *testing.T) {
	j, s := fixture(t, t.TempDir())
	defer j.Close()
	var logs bytes.Buffer
	h := Handler(context.Background(), s, slog.New(slog.NewJSONHandler(&logs, nil)))
	call := func(method, path, data string, header bool) *httptest.ResponseRecorder {
		r := httptest.NewRequest(method, "http://127.0.0.1"+path, strings.NewReader(data))
		if header {
			r.Header.Set("X-Gateway-Version", "1")
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		return w
	}
	for _, tc := range []struct {
		method, path, body string
		status             int
	}{
		{"GET", "/v1/capabilities", "", 200}, {"GET", "/v1/brokers/groww/profile", "", 200}, {"GET", "/health", "", 200},
		{"POST", "/v1/orders", `{"quantity":1.5}`, 400}, {"POST", "/v1/orders", `{} {}`, 400}, {"POST", "/v1/orders", `{"version":1,"typo":true}`, 400},
		{"GET", "/v1/events?after=99", "", 400}, {"GET", "/v1/orders/absent", "", 404},
	} {
		w := call(tc.method, tc.path, tc.body, true)
		if w.Code != tc.status {
			t.Fatal(tc.path, w.Code, w.Body)
		}
	}
	data, _ := json.Marshal(sample())
	if w := call("POST", "/v1/orders", string(data), false); w.Code != 403 {
		t.Fatal(w.Code)
	}
	s.adapters["upstox"].(*fixtureAdapter).loseReply = true
	w := call("POST", "/v1/orders", string(data), true)
	if w.Code != 202 || !strings.Contains(w.Body.String(), "UNKNOWN_OUTCOME") {
		t.Fatal(w.Code, w.Body)
	}
	var result struct{ Event Event }
	if e := json.Unmarshal(w.Body.Bytes(), &result); e != nil {
		t.Fatal(e)
	}
	path := "/v1/orders/" + result.Event.Order.ID
	if w = call("POST", path+"/reconcile", "", true); w.Code != 200 || !strings.Contains(w.Body.String(), "ACCEPTED") {
		t.Fatal(w.Code, w.Body)
	}
	if w = call("POST", path+"/modify", `{"version":1,"client_id":"modify","quantity":20,"price_paise":200}`, true); w.Code != 200 {
		t.Fatal(w.Body)
	}
	if w = call("POST", path+"/cancel", `{"version":1,"client_id":"cancel"}`, true); w.Code != 200 || !strings.Contains(w.Body.String(), "CANCELLED") {
		t.Fatal(w.Body)
	}
	if strings.Contains(logs.String(), "FIXCO") || strings.Contains(logs.String(), sample().Account) || !strings.Contains(logs.String(), "correlation_id") {
		t.Fatal("log redaction contract")
	}
}
func TestWebSocketReplayAndFollow(t *testing.T) {
	j, s := fixture(t, t.TempDir())
	defer j.Close()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	v, e := s.Place(ctx, sample())
	if e != nil {
		t.Fatal(e)
	}
	server := httptest.NewServer(Handler(ctx, s, nil))
	defer server.Close()
	ws, _, e := websocket.DefaultDialer.Dial("ws"+strings.TrimPrefix(server.URL, "http")+"/v1/stream?after=1", nil)
	if e != nil {
		t.Fatal(e)
	}
	defer ws.Close()
	ws.SetReadDeadline(time.Now().Add(3 * time.Second))
	var event Event
	if e = ws.ReadJSON(&event); e != nil || event.Cursor != v.Cursor {
		t.Fatal(event, e)
	}
	_, e = s.Change(ctx, v.Order.ID, "cancel", Change{Version: 1, Client: "cancel"})
	if e != nil {
		t.Fatal(e)
	}
	for _, state := range []string{"UNKNOWN", "CANCELLED"} {
		if e = ws.ReadJSON(&event); e != nil || event.Order.State != state {
			t.Fatal(event, e)
		}
	}
}
func TestModeBoundaries(t *testing.T) {
	for _, mode := range []string{"live", "fixture", "paper", "sandbox", "live_read_only"} {
		o := Options{Mode: mode, Catalog: FixtureCatalog()}
		if mode == "fixture" || mode == "paper" {
			o.Remote = map[string]RemoteConfig{"upstox": {Token: "fixture-only"}}
		}
		if _, e := New(nil, o); e == nil {
			t.Fatal("accepted invalid configuration", mode)
		}
	}
	j, e := OpenFile(t.TempDir(), "live_read_only")
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	opts := Options{Mode: "live_read_only", Catalog: FixtureCatalog(), Remote: map[string]RemoteConfig{"upstox": {Token: "synthetic"}}, Transport: transportFunc(func(*http.Request) (*http.Response, error) { t.Fatal("dispatched a write"); return nil, nil })}
	s, e := New(j, opts)
	if e != nil {
		t.Fatal(e)
	}
	if _, e = s.Place(context.Background(), sample()); e != Unsupported {
		t.Fatal(e)
	}
	if len(s.events) != 0 {
		t.Fatal("unsupported request journaled")
	}
}
