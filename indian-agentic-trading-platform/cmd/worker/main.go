// worker runs bounded, allowlisted research jobs. It has its own identity, no
// broker credential, no approval key and no order path: it can only claim a
// queued research job and call the adapter op its template names.
package main

import (
	"context"
	"crypto/rand"
	"log/slog"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/adapter"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/coordinator"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/mode"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/registry"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/scenario"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/store"
)

func fatal(err error) {
	slog.Error("worker cannot start", "err", err)
	os.Exit(1)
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
	scn := os.Getenv("IATP_SCENARIO")
	if scn == "" {
		scn = "india-demo-v1"
	}
	sc, err := scenario.Load(root, scn)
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
	// The worker never signs anything; it is given a throwaway key, not the approval key.
	throwaway := make([]byte, 32)
	_, _ = rand.Read(throwaway)
	ad := adapter.NewExec(root)
	ad.Timeout = 10 * time.Minute
	svc, err := coordinator.New(pool, ad, m, sc, throwaway, coordinator.Config{WorkerID: "research-worker"})
	if err != nil {
		fatal(err)
	}
	slog.Info("research worker started", "mode", m)
	for ctx.Err() == nil {
		did, err := svc.RunResearchOnce(ctx, "research-worker")
		if err != nil && ctx.Err() == nil {
			slog.Warn("research job error", "err", err)
		}
		if !did {
			select {
			case <-ctx.Done():
			case <-time.After(500 * time.Millisecond):
			}
		}
	}
}
