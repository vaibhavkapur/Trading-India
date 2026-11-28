package gateway

import (
	"context"
	"fmt"
	"os"
	"runtime"
	"time"
)

// Demo creates a fresh synthetic broker and journal, then actually closes and
// reopens storage. Errors in any advertised scenario fail the command.
func Demo() (map[string]any, error) {
	root, e := os.MkdirTemp("", "mbtg-demo-")
	if e != nil {
		return nil, e
	}
	defer os.RemoveAll(root)
	now := time.Date(2026, 11, 27, 4, 0, 0, 0, time.UTC)
	opts := Options{Mode: "fixture", Catalog: FixtureCatalog(), Clock: func() time.Time { return now }}
	open := func() (Journal, *Service, error) {
		j, e := OpenFile(root, "fixture")
		if e != nil {
			return nil, nil, e
		}
		s, e := New(j, opts)
		if e != nil {
			j.Close()
		}
		return j, s, e
	}
	j, s, e := open()
	if e != nil {
		return nil, e
	}
	defer func() { j.Close() }()
	ctx := context.Background()
	adapter := s.adapters["upstox"].(*fixtureAdapter)
	adapter.loseReply = true
	i := Intent{Version: 1, Client: "demo-001", Account: "demo", Broker: "upstox", Instrument: "NSE:CASH:FIXCO", Side: "BUY", Qty: 10, Price: 12345, Product: "DELIVERY"}
	first, e := s.Place(ctx, i)
	if e != Unknown || first.Order.State != "UNKNOWN" {
		return nil, fmt.Errorf("expected ambiguous acceptance")
	}
	second, e := s.Place(ctx, i)
	if e != Unknown || second.Cursor != first.Cursor || adapter.writes != 1 {
		return nil, fmt.Errorf("ambiguous intent dispatched twice")
	}
	bad := i
	bad.Product = "MARGIN"
	bad.Client = "invalid-product"
	if _, e = s.Place(ctx, bad); e != Unsupported || adapter.writes != 1 {
		return nil, fmt.Errorf("capability gate failed")
	}
	before := s.Health()
	if e = j.Close(); e != nil {
		return nil, e
	}
	next, restarted, e := open()
	if e != nil {
		return nil, e
	}
	j = next
	s = restarted
	recovered, e := s.Get(first.Order.ID)
	if e != nil || recovered.Order.State != "UNKNOWN" {
		return nil, fmt.Errorf("failed to recover pending intent")
	}
	ack, e := s.Reconcile(ctx, first.Order.ID)
	if e != nil || ack.Order.State != "ACCEPTED" {
		return nil, fmt.Errorf("missing broker evidence")
	}
	qty := i.Qty
	r := Report{Version: 1, OrderID: ack.Order.ID, BrokerID: ack.Order.BrokerID, State: "FILLED", Filled: &qty, Observed: now.Add(time.Second)}
	fill, e := s.FixtureReport(r)
	if e != nil {
		return nil, e
	}
	dup, e := s.FixtureReport(r)
	if e != nil || dup.Cursor != fill.Cursor {
		return nil, fmt.Errorf("duplicate report appended")
	}
	late, e := s.Reconcile(ctx, fill.Order.ID)
	if e != nil || late.Order.State != "FILLED" || late.Cursor != fill.Cursor {
		return nil, fmt.Errorf("late acknowledgement regressed state")
	}
	if s.Health()["provider_requests"] != uint64(0) || before["provider_requests"] != uint64(0) {
		return nil, fmt.Errorf("unexpected remote traffic")
	}
	const n = 100
	start := time.Now()
	for k := 0; k < n; k++ {
		i.Client = fmt.Sprintf("bench-%03d", k)
		i.Broker = brokers[k%len(brokers)]
		if _, e = s.Place(ctx, i); e != nil {
			return nil, e
		}
	}
	elapsed := time.Since(start)
	return map[string]any{
		"version": 1, "mode": "fixture", "fixture_date": FixtureDay, "instrument": i.Instrument, "quantity_shares": qty, "price_paise": i.Price, "notional_paise": qty * i.Price,
		"order_id": first.Order.ID, "initial_state": first.Order.State, "after_restart": recovered.Order.State, "after_reconcile": ack.Order.State, "final_state": late.Order.State, "dispatches_for_repeated_id": adapter.writes, "ignored_reports": s.ignored, "unsupported_product": Unsupported, "provider_requests": s.Health()["provider_requests"],
		"performance": map[string]any{"workload": "sequential distinct LIMIT intents, rotating four adapters, three synced journal appends each", "baseline": "single local file journal, one writer", "seed": "deterministic sequential IDs 000..099", "samples": n, "elapsed_us": elapsed.Microseconds(), "mean_us_per_intent": float64(elapsed.Nanoseconds()) / 1000 / n, "go": runtime.Version(), "os": runtime.GOOS, "arch": runtime.GOARCH},
		"assumptions": []string{"Synthetic cash equities and fixed IST session date", "Single writer, local filesystem", "Latency varies with storage and host load"}, "credentialed_broker_checks": "unverified",
	}, nil
}
