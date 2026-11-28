package adapter_test

import (
	"testing"
	"time"

	"trading-india/multi-broker-trading-gateway/adapter"
)

func TestConformance(t *testing.T) {
	cap := adapter.Capability{Version: 1, Broker: "dhan", Mode: "live_read_only", AsOf: "2026-11-28", Profile: "remote", Orders: "unsupported", Status: "unsupported"}
	if e := adapter.CheckCapability(cap); e != nil {
		t.Fatal(e)
	}
	p := adapter.Profile{Version: 1, Broker: "dhan", Source: "broker_profile", Observed: time.Now().UTC()}
	if e := adapter.CheckProfile(cap, p); e != nil {
		t.Fatal(e)
	}
	p.Broker = "upstox"
	if e := adapter.CheckProfile(cap, p); e != adapter.Invalid {
		t.Fatal(e)
	}
	cap.Orders = "sandbox"
	if e := adapter.CheckCapability(cap); e != adapter.Unsupported {
		t.Fatal(e)
	}
	filled := int64(5)
	r := adapter.Report{Version: 1, OrderID: "canonical", BrokerID: "external", State: "PARTIAL", Filled: &filled, Observed: time.Now().UTC()}
	if e := adapter.CheckReport(r, 10); e != nil {
		t.Fatal(e)
	}
	if e := adapter.CheckReport(r, 5); e != adapter.Invalid {
		t.Fatal(e)
	}
}
