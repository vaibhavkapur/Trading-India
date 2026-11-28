package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/signal"
	"runtime"
	"strings"
	"syscall"
	"time"

	"trading-india/instrument-master-service/internal/master"
)

func env(key, fallback string) string {
	if v, ok := os.LookupEnv(key); ok {
		return v
	}
	return fallback
}
func bad(msg string) error { return &master.Fault{Code: "INVALID_INPUT", Message: msg} }
func output(v any) error   { return json.NewEncoder(os.Stdout).Encode(v) }
func run(ctx context.Context, args []string, log *slog.Logger) error {
	if len(args) == 0 {
		return bad("command required: init, review, apply, request, serve or benchmark")
	}
	if env("TRADING_MODE", "fixture") != "fixture" {
		return &master.Fault{Code: "PERMISSION_DENIED", Message: "only fixture mode is enabled"}
	}
	var j master.Journal
	switch env("IM_STORE", "file") {
	case "file":
		dir := env("IM_DATA_DIR", ".local/journal")
		if dir == "" {
			return bad("empty journal path")
		}
		j = master.FileJournal(dir)
	case "postgres":
		j = master.PGJournal{PSQL: env("IM_PSQL", "psql")}
	default:
		return bad("unknown storage backend")
	}
	api := &master.API{Journal: j, Now: time.Now, Logger: log}
	switch args[0] {
	case "init":
		if len(args) != 1 {
			return bad("init takes no arguments")
		}
		return j.Init(ctx)
	case "apply", "review":
		if len(args) < 2 || len(args) > 3 || (len(args) == 3 && args[0] != "apply") {
			return bad("expected a manifest path and optional apply review id")
		}
		s, e := master.Load(args[1], time.Now())
		if e != nil {
			return e
		}
		id := ""
		if len(args) == 3 {
			id = args[2]
			if len(id) != 64 {
				return bad("invalid review id")
			}
		}
		d, e := master.Refresh(ctx, j, s, args[0] == "apply", id)
		if e != nil {
			return e
		}
		return output(d)
	case "request":
		if len(args) != 2 {
			return bad("request expects a local API path")
		}
		u, e := url.ParseRequestURI(args[1])
		if e != nil || u.IsAbs() || !strings.HasPrefix(args[1], "/") {
			return bad("local API path required")
		}
		w := httptest.NewRecorder()
		req := httptest.NewRequest("GET", args[1], nil).WithContext(ctx)
		api.ServeHTTP(w, req)
		return output(map[string]any{"status": w.Code, "body": json.RawMessage(w.Body.Bytes())})
	case "benchmark":
		if len(args) != 1 {
			return bad("benchmark takes no arguments")
		}
		h, e := j.History(ctx)
		if e != nil {
			return e
		}
		const n = 10000
		start := time.Now()
		for k := 0; k < n; k++ {
			date, symbol := "2026-11-20", "OLDFIX"
			if k%2 == 1 {
				date, symbol = "2026-11-27", "NEWFIX"
			}
			r, e := master.Lookup(h, master.Query{AsOf: date, Broker: "zerodha", Token: "77"})
			if e != nil {
				return e
			}
			if len(r.Candidates) != 1 || r.Candidates[0].Symbol != symbol {
				return bad("benchmark resolution failed")
			}
		}
		return output(map[string]any{
			"iterations": n, "correct_resolutions": n,
			"mean_ns_per_lookup": float64(time.Since(start).Nanoseconds()) / n,
			"workload":           "in-memory token 77, alternating two effective dates",
			"seed":               "fixed fixture v1; no randomness", "snapshots": len(h),
			"go": runtime.Version(), "os": runtime.GOOS, "arch": runtime.GOARCH,
		})
	case "serve":
		if len(args) != 1 {
			return bad("serve takes no arguments")
		}
		addr := env("IM_ADDR", "127.0.0.1:8080")
		host, _, e := net.SplitHostPort(addr)
		if e != nil || !net.ParseIP(host).IsLoopback() {
			return bad("serve requires a loopback IP and port")
		}
		srv := &http.Server{
			Addr: addr, Handler: api,
			ReadHeaderTimeout: 3 * time.Second, ReadTimeout: 5 * time.Second,
			WriteTimeout: 10 * time.Second, IdleTimeout: 30 * time.Second,
			MaxHeaderBytes: 16384,
		}
		listener, e := net.Listen("tcp", addr)
		if e != nil {
			return e
		}
		log.Info("listening", "addr", listener.Addr().String())
		done := make(chan struct{})
		go func() {
			select {
			case <-ctx.Done():
				shutdown, cancel := context.WithTimeout(context.Background(), 5*time.Second)
				defer cancel()
				_ = srv.Shutdown(shutdown)
			case <-done:
			}
		}()
		e = srv.Serve(listener)
		close(done)
		if errors.Is(e, http.ErrServerClosed) {
			return nil
		}
		return e
	default:
		return bad("unknown command")
	}
}
func main() {
	log := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	args := os.Args[1:]
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if len(args) > 0 && args[0] != "serve" {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, 30*time.Second)
		defer cancel()
	}
	start := time.Now()
	e := run(ctx, args, log)
	code := "OK"
	if e != nil {
		code = master.Code(e)
	}
	job := "unknown"
	if len(args) > 0 {
		switch args[0] {
		case "init", "review", "apply", "request", "serve", "benchmark":
			job = args[0]
		}
	}
	log.Info("job", "job", job, "job_id", fmt.Sprintf("%d-%d", os.Getpid(), start.UnixNano()), "code", code, "duration_us", time.Since(start).Microseconds())
	if e != nil {
		message := "operation unavailable"
		var f *master.Fault
		if errors.As(e, &f) {
			message = e.Error()
		}
		_ = output(map[string]any{"schema_version": 1, "error": master.Fault{Code: code, Message: message}})
		os.Exit(1)
	}
}
