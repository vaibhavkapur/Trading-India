package oms

import (
	"encoding/json"
	"testing"
	"time"

	"trading-india/oms/fixtures"
)

func place(id string) Command {
	return Command{Version: 1, ID: "place-" + id, OrderID: id, Action: "place", Order: &Spec{Instrument: "BSE:CASH:FIXCO", Broker: "upstox", Product: "DELIVERY", Side: "BUY", Terms: Terms{20, 12500}}}
}
func snapshot(id string, seq int64, state string, n int64) Evidence {
	return Evidence{Version: 1, ID: "event-" + id + "-" + time.Unix(seq, 0).UTC().Format("150405"), OrderID: id, Source: "fixture_gateway", Sequence: seq, Observed: Observation.Add(time.Duration(seq) * time.Second), Status: state, Cumulative: ptr(n)}
}
func TestCatalogContract(t *testing.T) {
	c, e := LoadCatalog(fixtures.Catalog)
	if e != nil {
		t.Fatal(e)
	}
	for _, row := range []struct{ broker, product, token string }{{"upstox", "D", "BSE_EQ|INE000F01001"}, {"zerodha", "CNC", "BSE:FIXCO"}} {
		s := *place("contract").Order
		s.Broker = row.broker
		o, e := c.newOrder(s, Day)
		if e != nil || o.Lot != 5 || o.Tick != 10 || o.BrokerProduct != row.product || o.Token != row.token {
			t.Fatal(o, e)
		}
	}
	for _, scenario := range []struct {
		name string
		edit func(*Spec)
		want Fault
	}{
		{"lot", func(s *Spec) { s.Quantity = 7 }, Invalid}, {"tick", func(s *Spec) { s.Price = 12501 }, Invalid}, {"zero", func(s *Spec) { s.Quantity = 0 }, Invalid}, {"cap", func(s *Spec) { s.Quantity = 1005 }, Invalid},
		{"product", func(s *Spec) { s.Product = "MARGIN" }, Unsupported}, {"broker", func(s *Spec) { s.Broker = "groww" }, Unsupported}, {"derivative", func(s *Spec) { s.Instrument = "NSE:FO:FIXINDEX" }, Unsupported}, {"direction", func(s *Spec) { s.Side = "OTHER" }, Invalid},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			s := *place("s").Order
			scenario.edit(&s)
			if _, e := c.newOrder(s, Day); e != scenario.want {
				t.Fatal(e)
			}
		})
	}
	if _, e = c.newOrder(*place("s").Order, "2026-12-01"); e != Stale {
		t.Fatal(e)
	}
	c.Version++
	bad, _ := json.Marshal(c)
	if _, e = LoadCatalog(bad); e != Invalid {
		t.Fatal(e)
	}
	if CheckMode("live") == nil || CheckMode("sandbox") == nil {
		t.Fatal("unsafe mode accepted")
	}
}
func TestEvidenceBoundary(t *testing.T) {
	for _, test := range []struct {
		edit func(*Evidence)
		want Fault
	}{
		{func(e *Evidence) { e.Source = "network" }, Denied}, {func(e *Evidence) { e.Sequence = 0 }, Invalid}, {func(e *Evidence) { e.Cumulative = nil }, Invalid}, {func(e *Evidence) { e.Status = "UNKNOWN" }, Invalid}, {func(e *Evidence) { e.Status = "EXPIRED" }, Unsupported}, {func(e *Evidence) { e.Fill = &Fill{ID: "bad", Quantity: 2} }, Invalid},
	} {
		b := snapshot("units", 1, "OPEN", 0)
		test.edit(&b)
		if e := validateEvidence(b); e != test.want {
			t.Fatal(e)
		}
	}
	var c Command
	for _, b := range []string{`{"version": 1} {}`, `{"version":"1"}`, `{"quantity":3.5}`, `{"token":"hidden"}`} {
		if Decode([]byte(b), &c) != Invalid {
			t.Fatal(b)
		}
	}
}
