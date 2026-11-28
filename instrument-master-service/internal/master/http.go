package master

import (
	"context"
	"encoding/json"
	"fmt"
	"log/slog"
	"net/http"
	"net/url"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type API struct {
	Journal Journal
	Now     func() time.Time
	Logger  *slog.Logger
	seq     atomic.Uint64
	mu      sync.Mutex
	counts  map[string]uint64
	elapsed time.Duration
}

func (a *API) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	start := time.Now()
	status := 200
	code := "OK"
	id := fmt.Sprintf("req-%d", a.seq.Add(1))
	w.Header().Set("X-Request-ID", id)
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
	defer cancel()
	body, err := a.route(ctx, r)
	if err != nil {
		code = Code(err)
		status = map[string]int{"INVALID_INPUT": 400, "NOT_FOUND": 404, "AMBIGUOUS_LOOKUP": 409, "UNSUPPORTED_CAPABILITY": 422, "SOURCE_UNAVAILABLE": 503, "PERMISSION_DENIED": 405}[code]
		if status == 0 {
			status = 500
		}
		if status == 405 {
			w.Header().Set("Allow", "GET")
		}
		msg := "registry unavailable"
		if f, ok := err.(*Fault); ok {
			msg = f.Message
		}
		payload := map[string]any{"schema_version": Version, "error": Fault{code, msg}, "request_id": id}
		if code == "AMBIGUOUS_LOOKUP" {
			payload["result"] = body
		}
		body = payload
	}
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(body)
	elapsed := time.Since(start)
	a.mu.Lock()
	if a.counts == nil {
		a.counts = map[string]uint64{}
	}
	a.counts[code]++
	a.elapsed += elapsed
	a.mu.Unlock()
	if a.Logger != nil {
		a.Logger.Info("request", "request_id", id, "code", code, "status", status, "duration_us", elapsed.Microseconds())
	}
}
func (a *API) route(ctx context.Context, r *http.Request) (any, error) {
	if r.Method != http.MethodGet {
		return nil, fail("PERMISSION_DENIED", "read-only API")
	}
	params, e := url.ParseQuery(r.URL.RawQuery)
	if e != nil {
		return nil, invalid("invalid query encoding")
	}
	var allowed []string
	switch r.URL.Path {
	case "/v1/instruments":
		allowed = []string{"symbol", "id", "exchange", "series", "segment", "broker", "as_of"}
	case "/v1/mappings":
		allowed = []string{"id", "broker", "token", "as_of"}
	case "/v1/capabilities":
		allowed = []string{"broker"}
	case "/health", "/v1/metrics":
	default:
		return nil, fail("NOT_FOUND", "unknown endpoint")
	}
	for key, values := range params {
		if !slices.Contains(allowed, key) || len(values) != 1 || values[0] == "" {
			return nil, invalid("unknown, repeated or empty query field")
		}
	}
	switch r.URL.Path {
	case "/v1/capabilities":
		caps := Capabilities()
		b := params.Get("broker")
		if b != "" {
			if !slices.Contains(Brokers, b) {
				return nil, fail("UNSUPPORTED_CAPABILITY", "unknown broker")
			}
			caps = slices.DeleteFunc(caps, func(c Capability) bool { return c.Broker != b })
		}
		return map[string]any{"schema_version": Version, "mode": "fixture", "brokers": caps}, nil
	case "/v1/metrics":
		a.mu.Lock()
		defer a.mu.Unlock()
		counts := map[string]uint64{}
		for k, v := range a.counts {
			counts[k] = v
		}
		return map[string]any{"schema_version": Version, "requests_by_outcome": counts, "duration_us_total": a.elapsed.Microseconds()}, nil
	}
	h, e := a.Journal.History(ctx)
	if e != nil {
		return nil, e
	}
	now := a.Now()
	if r.URL.Path == "/health" {
		if len(h) == 0 {
			return nil, fail("SOURCE_UNAVAILABLE", "empty journal")
		}
		s := h[len(h)-1]
		coverage := map[string]int{}
		age := map[string]int64{}
		for _, r := range s.Rows {
			coverage[r.Broker]++
		}
		for _, src := range s.Sources {
			age[src.Broker] = int64(now.Sub(src.Observed).Seconds())
		}
		return map[string]any{
			"schema_version": Version, "status": "ready", "mode": "fixture", "snapshots": len(h),
			"latest_effective_date": s.Effective, "source_rows": coverage, "source_age_seconds": age,
		}, nil
	}
	asOf := params.Get("as_of")
	if asOf == "" {
		asOf = Today(now)
	}
	return Lookup(h, Query{
		AsOf: asOf, Symbol: strings.ToUpper(params.Get("symbol")), ID: params.Get("id"),
		Exchange: params.Get("exchange"), Series: params.Get("series"), Segment: params.Get("segment"),
		Broker: params.Get("broker"), Token: params.Get("token"),
	})
}
