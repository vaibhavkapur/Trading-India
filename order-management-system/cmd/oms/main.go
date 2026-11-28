package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"trading-india/oms/internal/oms"
)

func env(k, def string) string {
	if s := os.Getenv(k); s != "" {
		return s
	}
	return def
}
func run(ctx context.Context, action string) error {
	if e := oms.CheckMode(os.Getenv("TRADING_MODE")); e != nil {
		return e
	}
	file := env("OMS_DB", "build/orders.sqlite")
	pg := os.Getenv("OMS_POSTGRES_URL")
	demo := action == "demo" || action == "report" || action == "serve-demo"
	if demo {
		dir, e := os.MkdirTemp("", "oms-fixture-*")
		if e != nil {
			return e
		}
		defer os.RemoveAll(dir)
		file = filepath.Join(dir, "fixture.sqlite")
		pg = ""
	}
	if pg == "" {
		if e := os.MkdirAll(filepath.Dir(file), 0700); e != nil {
			return e
		}
	}
	boot, cancel := context.WithTimeout(ctx, 10*time.Second)
	s, e := oms.Open(boot, file, pg)
	cancel()
	if e != nil {
		return e
	}
	defer s.Close()
	out := json.NewEncoder(os.Stdout)
	out.SetIndent("", "  ")
	if demo {
		r, e := oms.Demo(ctx, s)
		if e != nil {
			return e
		}
		if action != "serve-demo" {
			return out.Encode(r)
		}
	}
	switch action {
	case "verify", "rebuild":
		n, e := s.Replay(ctx, action == "rebuild")
		if e != nil {
			return e
		}
		return out.Encode(map[string]any{"orders": n, "operation": action, "ok": true})
	case "serve", "serve-demo":
		if _, e = s.Replay(ctx, true); e != nil {
			return e
		}
		addr := env("OMS_LISTEN", "127.0.0.1:8094")
		host, _, e := net.SplitHostPort(addr)
		if e != nil || !net.ParseIP(host).IsLoopback() {
			return oms.Denied
		}
		listener, e := net.Listen("tcp", addr)
		if e != nil {
			return e
		}
		defer listener.Close()
		log := slog.New(slog.NewJSONHandler(os.Stderr, nil))
		a := oms.NewAPI(s, log)
		worker, stop := context.WithCancel(ctx)
		done := make(chan struct{})
		go func() { defer close(done); a.Worker(worker) }()
		defer func() { stop(); <-done }()
		srv := http.Server{Handler: a.Handler(), ReadHeaderTimeout: 3 * time.Second, ReadTimeout: 6 * time.Second, WriteTimeout: 8 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 16 << 10}
		shutdown := make(chan struct{})
		go func() {
			select {
			case <-ctx.Done():
				drain, c := context.WithTimeout(context.Background(), 5*time.Second)
				defer c()
				_ = srv.Shutdown(drain)
			case <-shutdown:
			}
		}()
		defer close(shutdown)
		log.Info("listening", "url", "http://"+listener.Addr().String(), "mode", "fixture")
		e = srv.Serve(listener)
		if errors.Is(e, http.ErrServerClosed) {
			return nil
		}
		return e
	default:
		return oms.Invalid
	}
}
func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: oms {serve|serve-demo|demo|report|verify|rebuild}")
		os.Exit(2)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	if e := run(ctx, os.Args[1]); e != nil {
		fmt.Fprintln(os.Stderr, "OMS:", oms.Code(e))
		os.Exit(1)
	}
}
