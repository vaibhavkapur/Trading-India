package oms

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"io"
	"log/slog"
	"mime"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"trading-india/oms/web"
)

type Metrics struct {
	mu     sync.Mutex
	counts map[string]int64
	micros int64
}

func (m *Metrics) record(kind string, err error, d time.Duration) {
	key := kind + ".ok"
	if err != nil {
		key = kind + "." + string(Code(err))
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.counts[key]++
	m.micros += d.Microseconds()
}
func (m *Metrics) snapshot() map[string]any {
	m.mu.Lock()
	defer m.mu.Unlock()
	c := map[string]int64{}
	for k, v := range m.counts {
		c[k] = v
	}
	return map[string]any{"counts": c, "processing_us": m.micros}
}

type API struct {
	Store   *Store
	Metrics Metrics
	Log     *slog.Logger
}

func NewAPI(s *Store, l *slog.Logger) *API {
	return &API{Store: s, Metrics: Metrics{counts: map[string]int64{}}, Log: l}
}
func status(err error) int {
	switch Code(err) {
	case Invalid:
		return 400
	case Denied:
		return 403
	case Missing:
		return 404
	case Conflict, Stale:
		return 409
	case Unsupported:
		return 422
	case Full:
		return 429
	default:
		return 503
	}
}
func body(r *http.Request, v any) error {
	media, _, _ := mime.ParseMediaType(r.Header.Get("Content-Type"))
	if media != "application/json" {
		return Invalid
	}
	b, e := io.ReadAll(io.LimitReader(r.Body, 16385))
	if e != nil || len(b) > 16384 {
		return Invalid
	}
	return Decode(b, v)
}

type endpoint func(*http.Request) (any, error)

func (a *API) route(mux *http.ServeMux, pattern, kind string, action endpoint) {
	mux.HandleFunc(pattern, func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		id := make([]byte, 8)
		_, _ = rand.Read(id)
		correlation := hex.EncodeToString(id)
		ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
		defer cancel()
		v, err := action(r.WithContext(ctx))
		duration := time.Since(start)
		a.Metrics.record(kind, err, duration)
		code := "ok"
		httpCode := 200
		if err != nil {
			code = string(Code(err))
			httpCode = status(err)
			v = map[string]string{"error": code, "correlation_id": correlation}
		}
		a.Log.Info("request", "operation", kind, "result", code, "duration_us", duration.Microseconds(), "correlation_id", correlation)
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Correlation-ID", correlation)
		w.WriteHeader(httpCode)
		_ = json.NewEncoder(w).Encode(v)
	})
}
func (a *API) Handler() http.Handler {
	m := http.NewServeMux()
	s := a.Store
	a.route(m, "GET /api/v1/health", "health", func(r *http.Request) (any, error) {
		if err := s.db.PingContext(r.Context()); err != nil {
			return nil, err
		}
		return map[string]any{"version": 1, "status": "ok", "mode": "fixture", "storage": s.Backend, "effective_date": Day, "catalog_observed_at": s.Catalog.Observed, "instrument_coverage": len(s.Catalog.Instruments)}, nil
	})
	a.route(m, "GET /api/v1/metrics", "metrics", func(r *http.Request) (any, error) { return a.diagnostics(r.Context()) })
	a.route(m, "GET /api/v1/orders", "orders", func(r *http.Request) (any, error) { return s.Orders(r.Context()) })
	a.route(m, "GET /api/v1/orders/{id}/events", "journal", func(r *http.Request) (any, error) { return s.History(r.Context(), r.PathValue("id")) })
	a.route(m, "GET /api/v1/outbox", "outbox", func(r *http.Request) (any, error) { return s.Outstanding(r.Context()) })
	a.route(m, "POST /api/v1/commands", "command", func(r *http.Request) (any, error) {
		var c Command
		if e := body(r, &c); e != nil {
			return nil, e
		}
		return s.Submit(r.Context(), c)
	})
	a.route(m, "POST /api/v1/evidence", "evidence", func(r *http.Request) (any, error) {
		var b Evidence
		if e := body(r, &b); e != nil {
			return nil, e
		}
		return s.Ingest(r.Context(), b)
	})
	a.route(m, "POST /api/v1/sandbox-receipts", "sandbox_receipt", func(r *http.Request) (any, error) {
		var v SandboxReceipt
		if e := body(r, &v); e != nil {
			return nil, e
		}
		return s.AcceptReceipt(r.Context(), v)
	})
	a.route(m, "POST /api/v1/baskets", "basket", func(r *http.Request) (any, error) {
		var b BasketRequest
		if e := body(r, &b); e != nil {
			return nil, e
		}
		return s.SubmitBasket(r.Context(), b)
	})
	a.route(m, "GET /api/v1/baskets/{id}", "basket_lookup", func(r *http.Request) (any, error) { return s.Basket(r.Context(), r.PathValue("id")) })
	m.Handle("GET /", http.FileServerFS(web.Assets))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		host := r.Host
		if h, _, e := net.SplitHostPort(host); e == nil {
			host = h
		}
		ip := net.ParseIP(strings.Trim(host, "[]"))
		origin := r.Header.Get("Origin")
		u, e := url.Parse(origin)
		if (host != "localhost" && (ip == nil || !ip.IsLoopback())) || (origin != "" && (e != nil || u.Host != r.Host)) {
			http.Error(w, string(Denied), 403)
			return
		}
		w.Header().Set("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		m.ServeHTTP(w, r)
	})
}
func (a *API) Worker(ctx context.Context) {
	ticker := time.NewTicker(350 * time.Millisecond)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			for i := 0; i < 32; i++ {
				start := time.Now()
				job, cancel := context.WithTimeout(ctx, 5*time.Second)
				worked, e := a.Store.Dispatch(job)
				cancel()
				if worked || e != nil {
					a.Metrics.record("dispatch", e, time.Since(start))
				}
				if e != nil {
					a.Log.Warn("dispatch", "result", Code(e))
					break
				}
				if !worked {
					break
				}
			}
		}
	}
}
