package oms

import (
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestAPI(t *testing.T) {
	s, _ := local(t)
	a := NewAPI(s, slog.New(slog.NewJSONHandler(io.Discard, nil))).Handler()
	call := func(method, path, body, origin string) *httptest.ResponseRecorder {
		r := httptest.NewRequest(method, "http://localhost"+path, strings.NewReader(body))
		r.Header.Set("Content-Type", "application/json")
		if origin != "" {
			r.Header.Set("Origin", origin)
		}
		w := httptest.NewRecorder()
		a.ServeHTTP(w, r)
		return w
	}
	for _, p := range []string{"/", "/vendor/react.js", "/vendor/react-dom.js", "/blotter.js", "/api/v1/orders", "/api/v1/outbox", "/api/v1/health"} {
		if w := call("GET", p, "", ""); w.Code != 200 {
			t.Fatalf("%s: %d", p, w.Code)
		}
	}
	c := jsonText(place("api"))
	for _, test := range []struct {
		payload, origin string
		want            int
	}{{c, "http://other.invalid", 403}, {"{}", "", 400}, {c + " garbage", "", 400}, {strings.Repeat("x", 17000), "", 400}, {c, "", 200}, {c, "", 200}} {
		w := call("POST", "/api/v1/commands", test.payload, test.origin)
		if w.Code != test.want {
			t.Fatal(w.Code, w.Body.String())
		}
	}
	if w := call("GET", "/api/v1/orders/api/events", "", ""); w.Code != 200 || !strings.Contains(w.Body.String(), "operator") {
		t.Fatal(w.Code, w.Body.String())
	}
	if w := call("GET", "/api/v1/metrics", "", ""); !strings.Contains(w.Body.String(), "command.INVALID_INPUT") {
		t.Fatal(w.Body.String())
	}
	s.Close()
	if w := call(http.MethodGet, "/api/v1/health", "", ""); w.Code != 503 || !strings.Contains(w.Body.String(), "SOURCE_UNAVAILABLE") {
		t.Fatal(w.Code, w.Body.String())
	}
}
