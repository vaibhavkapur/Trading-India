package main

import (
	"testing"

	g "trading-india/multi-broker-trading-gateway/internal/gateway"
)

func TestOptIn(t *testing.T) {
	t.Setenv("TRADING_MODE", "sandbox")
	t.Setenv("BROKER_ACCESS_CONFIRMED", "")
	if _, e := options(); e != g.Denied {
		t.Fatal(e)
	}
	t.Setenv("TRADING_MODE", "live")
	if _, e := options(); e != g.Invalid {
		t.Fatal(e)
	}
	t.Setenv("TRADING_MODE", "live_read_only")
	t.Setenv("BROKER_ACCESS_CONFIRMED", "yes")
	t.Setenv("READ_ONLY_BROKERS", "groww")
	t.Setenv("GROWW_READ_TOKEN", "test-token")
	o, e := options()
	if e != nil || len(o.Remote) != 1 || o.Remote["groww"].Token != "test-token" {
		t.Fatal("opt-in config")
	}
	t.Setenv("TRADING_MODE", "paper")
	o, e = options()
	if e != nil || len(o.Remote) != 0 {
		t.Fatal("paper loaded credentials")
	}
}
