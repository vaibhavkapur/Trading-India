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
	"strings"
	"syscall"
	"time"

	g "trading-india/multi-broker-trading-gateway/internal/gateway"
)

func setting(k, d string) string {
	if v, ok := os.LookupEnv(k); ok {
		return v
	}
	return d
}
func options() (g.Options, error) {
	o := g.Options{Mode: setting("TRADING_MODE", "fixture"), Catalog: g.FixtureCatalog(), Remote: map[string]g.RemoteConfig{}}
	switch o.Mode {
	case "fixture", "paper":
		return o, nil
	case "sandbox", "live_read_only":
		if os.Getenv("BROKER_ACCESS_CONFIRMED") != "yes" {
			return o, g.Denied
		}
	default:
		return o, g.Invalid
	}
	if o.Mode == "sandbox" {
		b, e := os.ReadFile(os.Getenv("SANDBOX_CATALOG"))
		if e != nil {
			return o, g.Invalid
		}
		o.Catalog, e = g.LoadCatalog(b)
		if e != nil {
			return o, e
		}
		o.Remote["upstox"] = g.RemoteConfig{Token: os.Getenv("UPSTOX_SANDBOX_TOKEN")}
	} else {
		for _, b := range strings.Split(os.Getenv("READ_ONLY_BROKERS"), ",") {
			o.Remote[b] = g.RemoteConfig{Token: os.Getenv(strings.ToUpper(b) + "_READ_TOKEN")}
			if b == "zerodha" {
				c := o.Remote[b]
				c.Key = os.Getenv("ZERODHA_API_KEY")
				o.Remote[b] = c
			}
		}
	}
	return o, nil
}
func run() error {
	if len(os.Args) != 2 {
		return errors.New("usage: gateway serve | demo")
	}
	switch os.Args[1] {
	case "demo":
		r, e := g.Demo()
		if e != nil {
			return e
		}
		out := json.NewEncoder(os.Stdout)
		out.SetIndent("", "  ")
		return out.Encode(r)
	case "serve":
	default:
		return errors.New("usage: gateway serve | demo")
	}
	o, e := options()
	if e != nil {
		return e
	}
	addr := setting("GATEWAY_ADDR", "127.0.0.1:8080")
	host, _, e := net.SplitHostPort(addr)
	if e != nil || !net.ParseIP(host).IsLoopback() {
		return errors.New("GATEWAY_ADDR requires a loopback IP")
	}
	var j g.Journal
	if dsn, ok := os.LookupEnv("GATEWAY_DATABASE_URL"); ok {
		if dsn == "" {
			return g.Invalid
		}
		j, e = g.OpenPostgres(dsn, o.Mode)
	} else {
		j, e = g.OpenFile(setting("GATEWAY_STATE_DIR", ".state"), o.Mode)
	}
	if e != nil {
		return errors.New("journal unavailable or locked")
	}
	defer j.Close()
	svc, e := g.New(j, o)
	if e != nil {
		return e
	}
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	log := slog.New(slog.NewJSONHandler(os.Stderr, nil))
	server := &http.Server{Addr: addr, Handler: g.Handler(ctx, svc, log), ReadHeaderTimeout: 3 * time.Second, ReadTimeout: 8 * time.Second, WriteTimeout: 15 * time.Second, IdleTimeout: 30 * time.Second, MaxHeaderBytes: 16384}
	listener, e := net.Listen("tcp", addr)
	if e != nil {
		return errors.New("loopback listener unavailable")
	}
	done := make(chan error, 1)
	go func() { done <- server.Serve(listener) }()
	log.Info("gateway listening", "mode", o.Mode, "address", listener.Addr().String())
	select {
	case e := <-done:
		return e
	case <-ctx.Done():
		stop, c := context.WithTimeout(context.Background(), 10*time.Second)
		defer c()
		return server.Shutdown(stop)
	}
}
func main() {
	if e := run(); e != nil {
		fmt.Fprintln(os.Stderr, e)
		os.Exit(1)
	}
}
