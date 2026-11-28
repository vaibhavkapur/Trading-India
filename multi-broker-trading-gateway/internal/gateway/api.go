package gateway

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"io"
	"log/slog"
	"net"
	"net/http"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"
)

type API struct {
	service  *Service
	logger   *slog.Logger
	stop     context.Context
	mu       sync.Mutex
	counts   map[string]int
	duration time.Duration
	streams  chan struct{}
}

func Handler(ctx context.Context, s *Service, l *slog.Logger) http.Handler {
	a := &API{service: s, logger: l, stop: ctx, counts: map[string]int{}, streams: make(chan struct{}, 32)}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /v1/capabilities", a.wrap("capabilities", func(r *http.Request) (any, error) { return s.Capabilities(), nil }))
	mux.HandleFunc("GET /v1/brokers/{broker}/profile", a.wrap("profile", func(r *http.Request) (any, error) { return s.Profile(r.Context(), r.PathValue("broker")) }))
	mux.HandleFunc("GET /v1/orders/{id}", a.wrap("lookup", func(r *http.Request) (any, error) { return s.Get(r.PathValue("id")) }))
	mux.HandleFunc("POST /v1/orders", a.wrap("place", func(r *http.Request) (any, error) {
		var i Intent
		if e := body(r, &i); e != nil {
			return nil, e
		}
		return s.Place(r.Context(), i)
	}))
	for _, op := range []string{"modify", "cancel"} {
		mux.HandleFunc("POST /v1/orders/{id}/"+op, a.wrap(op, func(r *http.Request) (any, error) {
			var ch Change
			if e := body(r, &ch); e != nil {
				return nil, e
			}
			return s.Change(r.Context(), r.PathValue("id"), op, ch)
		}))
	}
	mux.HandleFunc("POST /v1/orders/{id}/reconcile", a.wrap("reconcile", func(r *http.Request) (any, error) { return s.Reconcile(r.Context(), r.PathValue("id")) }))
	mux.HandleFunc("POST /v1/fixture/reports", a.wrap("fixture_report", func(r *http.Request) (any, error) {
		var report Report
		if e := body(r, &report); e != nil {
			return nil, e
		}
		return s.FixtureReport(report)
	}))
	mux.HandleFunc("GET /v1/events", a.wrap("events", func(r *http.Request) (any, error) {
		n, e := cursor(r)
		if e != nil {
			return nil, e
		}
		events, _, e := s.batch(n)
		return events, e
	}))
	mux.HandleFunc("GET /v1/stream", a.stream)
	mux.HandleFunc("GET /health", a.wrap("health", func(r *http.Request) (any, error) {
		h := s.Health()
		a.mu.Lock()
		h["requests_by_result"] = cloneCounts(a.counts)
		h["total_request_us"] = a.duration.Microseconds()
		a.mu.Unlock()
		if h["journal_healthy"] == false {
			return h, Unavailable
		}
		return h, nil
	}))
	admissions := make(chan struct{}, 64)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		select {
		case admissions <- struct{}{}:
			defer func() { <-admissions }()
		default:
			writeJSON(w, 503, map[string]Code{"error": Limited})
			return
		}
		host, _, e := net.SplitHostPort(r.Host)
		if e != nil {
			host = r.Host
		}
		ip := net.ParseIP(strings.Trim(host, "[]"))
		if (host != "localhost" && (ip == nil || !ip.IsLoopback())) || (r.Method == "POST" && r.Header.Get("X-Gateway-Version") != "1") {
			writeJSON(w, 403, map[string]Code{"error": Denied})
			return
		}
		mux.ServeHTTP(w, r)
	})
}
func cloneCounts(m map[string]int) map[string]int {
	c := make(map[string]int, len(m))
	for k, v := range m {
		c[k] = v
	}
	return c
}
func body(r *http.Request, v any) error {
	b, e := io.ReadAll(io.LimitReader(r.Body, 16385))
	if e != nil || len(b) > 16384 {
		return Invalid
	}
	return decode(b, v)
}
func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}
func httpStatus(c Code) int {
	switch c {
	case Invalid:
		return 400
	case Unsupported:
		return 422
	case Denied:
		return 403
	case Conflict, Stale:
		return 409
	case Missing:
		return 404
	case Limited:
		return 429
	case Unknown:
		return 202
	default:
		return 503
	}
}
func (a *API) wrap(op string, f func(*http.Request) (any, error)) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		var id [12]byte
		rand.Read(id[:])
		correlation := hex.EncodeToString(id[:])
		w.Header().Set("X-Correlation-ID", correlation)
		start := time.Now()
		v, e := f(r)
		status := 200
		result := "ok"
		if e != nil {
			code := codeOf(e)
			status = httpStatus(code)
			result = string(code)
			out := map[string]any{"version": 1, "error": code}
			if event, ok := v.(Event); ok && event.Cursor > 0 {
				out["event"] = event
			}
			if op == "health" {
				out["health"] = v
			}
			v = out
		}
		duration := time.Since(start)
		a.mu.Lock()
		a.counts[op+"/"+result]++
		a.duration += duration
		a.mu.Unlock()
		if a.logger != nil {
			a.logger.Info("request", "operation", op, "result", result, "correlation_id", correlation, "elapsed_us", duration.Microseconds())
		}
		writeJSON(w, status, v)
	}
}
func cursor(r *http.Request) (int, error) {
	v := r.URL.Query().Get("after")
	if v == "" {
		return 0, nil
	}
	n, e := strconv.Atoi(v)
	if e != nil || n < 0 {
		return 0, Invalid
	}
	return n, nil
}
func (a *API) stream(w http.ResponseWriter, r *http.Request) {
	n, e := cursor(r)
	if e == nil {
		_, _, e = a.service.batch(n)
	}
	if e != nil {
		writeJSON(w, 400, map[string]Code{"error": Invalid})
		return
	}
	select {
	case a.streams <- struct{}{}:
		defer func() { <-a.streams }()
	default:
		writeJSON(w, 503, map[string]Code{"error": Limited})
		return
	}
	u := websocket.Upgrader{HandshakeTimeout: 3 * time.Second}
	c, e := u.Upgrade(w, r, nil)
	if e != nil {
		return
	}
	defer c.Close()
	done := make(chan struct{})
	c.SetReadLimit(512)
	go func() {
		defer close(done)
		for {
			if _, _, e := c.ReadMessage(); e != nil {
				return
			}
		}
	}()
	heartbeat := time.NewTicker(15 * time.Second)
	defer heartbeat.Stop()
	for {
		events, wake, e := a.service.batch(n)
		if e != nil {
			return
		}
		for _, ev := range events {
			c.SetWriteDeadline(time.Now().Add(3 * time.Second))
			if c.WriteJSON(ev) != nil {
				return
			}
			n = ev.Cursor
		}
		if len(events) > 0 {
			continue
		}
		select {
		case <-done:
			return
		case <-a.stop.Done():
			return
		case <-wake:
		case <-heartbeat.C:
			if c.WriteControl(websocket.PingMessage, nil, time.Now().Add(3*time.Second)) != nil {
				return
			}
		}
	}
}
