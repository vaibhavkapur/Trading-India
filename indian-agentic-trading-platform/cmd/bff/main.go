// bff is the only exposed process: sessions, CSRF, scope and a fixed route allowlist.
package main

import (
	"context"
	"encoding/hex"
	"fmt"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"syscall"
	"time"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/bff"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/mode"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/registry"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/store"
)

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

func fatal(err error) {
	slog.Error("bff cannot start", "err", err)
	os.Exit(1)
}

func port(raw string) int {
	u, err := url.Parse(raw)
	if err != nil {
		fatal(err)
	}
	p, err := strconv.Atoi(u.Port())
	if err != nil {
		fatal(fmt.Errorf("upstream %q needs an explicit port", raw))
	}
	return p
}

func main() {
	slog.SetDefault(slog.New(slog.NewJSONHandler(os.Stderr, nil)))
	m, err := mode.FromEnv()
	if err != nil {
		fatal(err)
	}
	root, err := registry.Root()
	if err != nil {
		fatal(err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()
	dsn, err := store.DSN(m)
	if err != nil {
		fatal(err)
	}
	pool, err := store.Open(ctx, dsn)
	if err != nil {
		fatal(err)
	}
	defer pool.Close()
	secret, err := hex.DecodeString(os.Getenv("IATP_SERVICE_SECRET"))
	if err != nil {
		fatal(err)
	}
	coord, orch := env("IATP_COORDINATOR_URL", "http://127.0.0.1:8081"), env("IATP_ORCHESTRATOR_URL", "http://127.0.0.1:8000")
	webDir := filepath.Join(root, "web", "dist")
	if _, err := os.Stat(webDir); err != nil {
		webDir = ""
	}
	// The BFF can reach exactly two loopback ports: the coordinator and the orchestrator.
	client := mode.LocalPolicy(m, port(coord), port(orch)).Client()
	client.Timeout = 120 * time.Second
	srv, err := bff.New(bff.Config{Mode: m, DB: pool, CoordinatorURL: coord, OrchestratorURL: orch, ServiceSecret: secret,
		DevLoginCode: os.Getenv("IATP_DEV_LOGIN_CODE"), WebDir: webDir, AllowedOrigin: os.Getenv("IATP_ALLOWED_ORIGIN"), Client: client})
	if err != nil {
		fatal(err)
	}
	addr := env("IATP_BFF_ADDR", "127.0.0.1:8080")
	hs := &http.Server{Addr: addr, Handler: srv.Handler(), ReadHeaderTimeout: 5 * time.Second}
	go func() {
		<-ctx.Done()
		sh, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		_ = hs.Shutdown(sh)
	}()
	slog.Info("bff listening", "addr", addr, "mode", m, "web", webDir != "")
	if err := hs.ListenAndServe(); err != nil && err != http.ErrServerClosed {
		fatal(err)
	}
}
