// Command policy-gate runs the deterministic gate and the fixture venue.
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/clock"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/config"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/gate"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/httpapi"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/metrics"
	"github.com/vaibhavkapur/trading-india/agentic-trading-platform/gate/internal/policy"
)

func run(log *slog.Logger) error {
	cfg, err := config.Load(os.Getenv)
	if err != nil {
		return fmt.Errorf("configuration: %w", err)
	}
	bundle, err := policy.LoadBundle(cfg.PolicyFile)
	if err != nil {
		return err
	}
	fees, err := policy.LoadFeeSchedule(cfg.FeesFile)
	if err != nil {
		return err
	}

	fixtureClock := clock.NewFixture(cfg.FixtureNow, cfg.FixtureTicking)
	registry := metrics.New()
	svc, err := gate.New(gate.Options{
		Mode: cfg.Mode, DataDir: cfg.DataDir, FixturesDir: cfg.FixturesDir,
		Bundle: bundle, Fees: fees, Clock: fixtureClock, FixtureClock: fixtureClock,
		ApprovalSecret: cfg.ApprovalSecret, Metrics: registry, Logger: log,
	})
	if err != nil {
		return err
	}
	defer svc.Close()

	account, owner := svc.Account()
	creds := []httpapi.Credential{
		{Token: cfg.AgentToken, Principal: gate.Principal{
			ID: cfg.AgentID, Kind: gate.KindAgent, UserID: owner, AccountID: account, Scopes: gate.AgentScopes()}},
		{Token: cfg.ApproverToken, Principal: gate.Principal{
			ID: owner, Kind: gate.KindHuman, UserID: owner, AccountID: account, Scopes: gate.ApproverScopes()}},
		{Token: cfg.AdminToken, Principal: gate.Principal{
			ID: "fixture-admin", Kind: gate.KindAdmin, Scopes: gate.AdminScopes()}},
	}

	listener, err := net.Listen("tcp", cfg.Addr)
	if err != nil {
		return fmt.Errorf("listen on %s: %w", cfg.Addr, err)
	}
	server := &http.Server{
		Handler:           httpapi.New(svc, creds, registry, log),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}

	health := svc.Health()
	log.Info("policy gate listening",
		"addr", listener.Addr().String(), "mode", cfg.Mode, "environment", health.Environment,
		"policy", bundle.PolicyID+" "+bundle.Version, "clock", health.ClockKind, "now", health.Now,
		"status", health.Status, "dev_credentials", cfg.UsingDevCredentials)
	if cfg.UsingDevCredentials {
		log.Warn("development placeholder credentials are active; this listener must stay on loopback")
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	errc := make(chan error, 1)
	go func() { errc <- server.Serve(listener) }()
	select {
	case err := <-errc:
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	case <-ctx.Done():
		shutdown, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if err := server.Shutdown(shutdown); err != nil {
			return err
		}
		log.Info("policy gate stopped")
	}
	return nil
}

func main() {
	log := slog.New(slog.NewJSONHandler(os.Stderr, &slog.HandlerOptions{Level: slog.LevelInfo}))
	if err := run(log); err != nil {
		log.Error("policy gate failed to start or stopped with an error", "error", err.Error())
		os.Exit(1)
	}
}
