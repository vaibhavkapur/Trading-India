package replay

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"reflect"
	"testing"
	"time"

	"trading-india/market-data-aggregator/internal/market"
)

func fixture(t *testing.T) Bundle {
	t.Helper()
	b, err := Load()
	if err != nil {
		t.Fatal(err)
	}
	return b
}
func TestScenarioGoldenDemo(t *testing.T) {
	b := fixture(t)
	got, err := Run(t.Context(), b)
	if err != nil {
		t.Fatal(err)
	}
	// Compare JSON objects to pin the public contract, including explicit nulls and field names.
	var expected struct {
		Replay json.RawMessage `json:"replay"`
	}
	data, err := os.ReadFile("../../examples/validation.json")
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(data, &expected); err != nil {
		t.Fatal(err)
	}
	actual, err := json.Marshal(got)
	if err != nil {
		t.Fatal(err)
	}
	var a, before any
	if json.Unmarshal(actual, &a) != nil || json.Unmarshal(expected.Replay, &before) != nil || !reflect.DeepEqual(a, before) {
		t.Fatalf("fixture replay differs from published example: %s", actual)
	}
	again, err := Run(t.Context(), b)
	if err != nil || !reflect.DeepEqual(got, again) {
		t.Fatal("non-deterministic replay", err)
	}
	if got.Connections["upstox"].Batches != 2 || got.Metrics["groww"].Late != 1 || got.Metrics["upstox"].Dropped != 1 || got.Metrics["zerodha"].Errors[market.Invalid] != 1 {
		t.Fatal(got.Metrics)
	}
	if bytes.Contains(actual, []byte("hnd_")) || bytes.Contains(actual, []byte("marketdata.read")) {
		t.Fatal("gateway metadata leaked")
	}
}
func TestScenarioUnavailableAndUnauthorized(t *testing.T) {
	b := fixture(t)
	h := b.Issued[b.Config.HandleIDs["dhan"]]
	h.Status = "revoked"
	b.Issued[b.Config.HandleIDs["dhan"]] = h
	r, err := New(b)
	if err != nil {
		t.Fatal(err)
	}
	r.mocks["upstox"].OfflineAttempts = 10
	for _, s := range b.Config.Steps {
		if err = r.Apply(t.Context(), s); err != nil {
			t.Fatal(err)
		}
	}
	result, err := r.Finish()
	if err != nil {
		t.Fatal(err)
	}
	if len(result.Snapshots) != 2 || result.Connections["dhan"].Connected || result.Connections["upstox"].Attempts != 6 || result.Health != "degraded" || result.Metrics["dhan"].Errors[market.Permission] != 1 || result.Metrics["upstox"].Errors[market.Unavailable] == 0 {
		t.Fatal(result)
	}
}
func TestScenarioRetention(t *testing.T) {
	b := fixture(t)
	b.Config.Steps = append(b.Config.Steps, Step{Op: "drain", MS: 60100})
	out, err := Run(t.Context(), b)
	if err != nil || len(out.Snapshots)+len(out.Gaps)+len(out.Quarantine) != 0 || out.Metrics["upstox"].Dropped != 1 {
		t.Fatal(out, err)
	}
	// Undrained events expire at the same boundary as snapshots.
	b.Config.Steps = []Step{{Op: "connect", Source: "zerodha", Generation: 1}, {Op: "frame", Source: "zerodha", Generation: 1, Frame: "kite.bin"}, {Op: "drain", MS: 60000}}
	out, err = Run(t.Context(), b)
	if err != nil || len(out.Snapshots) != 0 || out.Metrics["zerodha"].Expired != 1 {
		t.Fatal(out, err)
	}
}
func TestScenarioFrameAtomicity(t *testing.T) {
	b := fixture(t)
	b.Frames["mixed"] = []byte(`{"ltp":{"NSE":{"CASH":{"3000":{"ltp":99},"4000":{"ltp":90}}}}}`)
	b.Config.Steps = []Step{{Op: "connect", Source: "groww", Generation: 1}, {Op: "frame", Source: "groww", Generation: 1, Frame: "mixed"}}
	out, err := Run(t.Context(), b)
	if err != nil || len(out.Snapshots) != 0 || out.Metrics["groww"].Errors[market.Permission] != 1 {
		t.Fatal(out, err)
	}
}
func TestConfigAndCancellation(t *testing.T) {
	b := fixture(t)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if _, err := Run(ctx, b); err != context.Canceled {
		t.Fatal(err)
	}
	for _, mode := range []string{"", "live", "sandbox", "live_read_only"} {
		b.Config.Mode = mode
		if _, err := New(b); err != market.Permission {
			t.Fatal(err)
		}
	}
	b = fixture(t)
	b.Config.Synthetic = false
	if _, err := New(b); err != market.Permission {
		t.Fatal(err)
	}
	b = fixture(t)
	b.Config.Capacity = 0
	if _, err := New(b); err != market.Invalid {
		t.Fatal(err)
	}
}
func TestOrderingTieAndFreshness(t *testing.T) {
	a := time.Unix(1000, 0).UTC()
	old := a.Add(-time.Second)
	next := a.Add(time.Second)
	e := market.Event{ID: "b", Received: a, Quote: market.Quote{Provider: &a}}
	p := e
	p.ID = "a"
	if !newer(e, p) || newer(p, e) || newer(e, e) {
		t.Fatal("unstable tie")
	}
	p.Received = next
	if newer(e, p) {
		t.Fatal("receive-time tie break")
	}
	p.Provider = &old
	if !newer(e, p) {
		t.Fatal("observation time ordering")
	}
	m, _ := NewMonitor(1, time.Second, time.Minute)
	e.Source = "groww"
	e.Instrument = "NSE:CASH:X"
	m.enqueue(e)
	m.drain(a)
	k := "groww/NSE:CASH:X"
	if m.snapshots(next)[k].State != "fresh" || m.snapshots(next.Add(time.Millisecond))[k].State != string(market.Stale) {
		t.Fatal("freshness boundary")
	}
}
func TestLoad(t *testing.T) {
	b := fixture(t)
	for _, c := range []struct{ batch, drop int }{{1, 0}, {8, 3072}} {
		first, err := Measure(t.Context(), b, c.batch)
		if err != nil {
			t.Fatal(err)
		}
		again, err := Measure(t.Context(), b, c.batch)
		if err != nil || first.Digest != again.Digest || first.Dropped != c.drop || first.Rejected != 0 || first.Enqueued+first.Dropped != 4096 || first.FramesPerSecond <= 0 {
			t.Fatal(first, again, err)
		}
	}
}

func TestScenarioUnissuedReference(t *testing.T) {
	b := fixture(t)
	b.Config.HandleIDs["groww"] = "hnd_unissued"
	out, err := Run(t.Context(), b)
	if err != nil || out.Connections["groww"].Connected || out.Metrics["groww"].Errors[market.Permission] != 1 || len(out.Snapshots) != 3 {
		t.Fatal(out, err)
	}
}

func TestScenarioPrivateConsumer(t *testing.T) {
	b := fixture(t)
	var sources []string
	_, err := RunTo(t.Context(), b, func(e market.Event) error { sources = append(sources, e.Source); return nil })
	if err != nil || !reflect.DeepEqual(sources, []string{"zerodha", "groww", "upstox", "dhan"}) {
		t.Fatal(sources, err)
	}
	r, err := New(b)
	if err != nil {
		t.Fatal(err)
	}
	var sent []string
	interrupted := false
	r.monitor.consume = func(e market.Event) error {
		if len(sent) == 1 && !interrupted {
			interrupted = true
			return market.Unavailable
		}
		sent = append(sent, e.ID)
		return nil
	}
	for _, s := range b.Config.Steps {
		err := r.Apply(t.Context(), s)
		if err == market.Unavailable && s.Op == "drain" {
			err = r.Apply(t.Context(), s)
		}
		if err != nil {
			t.Fatal(err)
		}
	}
	if !interrupted || len(sent) != 4 || sent[0] == sent[1] {
		t.Fatal(sent)
	}
}

func TestUnknownObservationAge(t *testing.T) {
	at := time.Unix(1000, 0).UTC()
	m, _ := NewMonitor(1, time.Second, time.Minute)
	m.enqueue(market.Event{Source: "groww", Instrument: "NSE:CASH:X", Received: at})
	if err := m.drain(at); err != nil {
		t.Fatal(err)
	}
	snap := m.snapshots(at)["groww/NSE:CASH:X"]
	if snap.ObservationAgeMS != nil || snap.State != "unknown_observation_time" {
		t.Fatal(snap)
	}
}
