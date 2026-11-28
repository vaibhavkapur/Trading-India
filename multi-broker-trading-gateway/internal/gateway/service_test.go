package gateway

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

func sample() Intent {
	return Intent{Version: 1, Client: "alpha", Account: "demo", Broker: "upstox", Instrument: "NSE:CASH:FIXCO", Side: "BUY", Qty: 10, Price: 12345, Product: "DELIVERY"}
}
func fixture(t *testing.T, dir string) (Journal, *Service) {
	t.Helper()
	j, e := OpenFile(dir, "fixture")
	if e != nil {
		t.Fatal(e)
	}
	s, e := New(j, Options{Mode: "fixture", Catalog: FixtureCatalog()})
	if e != nil {
		t.Fatal(e)
	}
	return j, s
}
func TestPolicy(t *testing.T) {
	c := FixtureCatalog()
	for _, tc := range []struct {
		name   string
		change func(*Intent)
		want   Code
	}{
		{"schema", func(i *Intent) { i.Version = 2 }, Invalid}, {"side", func(i *Intent) { i.Side = "SHORT" }, Invalid}, {"decimal tick", func(i *Intent) { i.Price = 12344 }, Invalid},
		{"quantity", func(i *Intent) { i.Qty = 0 }, Invalid}, {"limits", func(i *Intent) { i.Qty = 1001 }, Denied}, {"account", func(i *Intent) { i.Account = "else" }, Denied},
		{"BSE lot", func(i *Intent) { i.Instrument = "BSE:CASH:FIXCO"; i.Price = 100; i.Qty = 2 }, Invalid}, {"product", func(i *Intent) { i.Product = "FUT" }, Unsupported},
		{"missing", func(i *Intent) { i.Instrument = "NSE:CASH:ABSENT" }, Unsupported}, {"client id", func(i *Intent) { i.Client = "bad key" }, Invalid},
	} {
		t.Run(tc.name, func(t *testing.T) {
			i := sample()
			tc.change(&i)
			if _, e := c.convert(i, FixtureDay); e != tc.want {
				t.Fatal(e)
			}
		})
	}
	for _, i := range c.Instruments {
		for _, b := range brokers {
			v := sample()
			v.Instrument = i.ID
			v.Broker = b
			v.Price = 100
			token, e := c.convert(v, FixtureDay)
			if e != nil || token != i.Tokens[b] {
				t.Fatal(token, e)
			}
		}
	}
	if _, e := c.convert(sample(), "2027-01-01"); e != Stale {
		t.Fatal(e)
	}
	if _, e := LoadCatalog([]byte(`{"version":1,"unknown":true}`)); e != Invalid {
		t.Fatal(e)
	}
}
func TestConcurrentIdempotencyAndCommands(t *testing.T) {
	j, s := fixture(t, t.TempDir())
	defer j.Close()
	ctx := context.Background()
	var wg sync.WaitGroup
	for n := 0; n < 20; n++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if _, e := s.Place(ctx, sample()); e != nil {
				t.Error(e)
			}
		}()
	}
	wg.Wait()
	a := s.adapters["upstox"].(*fixtureAdapter)
	if a.writes != 1 || len(s.orders) != 1 {
		t.Fatal(a.writes)
	}
	i := sample()
	i.Price = 100
	if _, e := s.Place(ctx, i); e != Conflict {
		t.Fatal(e)
	}
	base, _ := s.Place(ctx, sample())
	ch := Change{1, "change", 15, 12400}
	v, e := s.Change(ctx, base.Order.ID, "modify", ch)
	if e != nil || v.Order.Intent.Qty != 15 {
		t.Fatal(v, e)
	}
	cancel := Change{Version: 1, Client: "stop"}
	v, e = s.Change(ctx, base.Order.ID, "cancel", cancel)
	if e != nil || v.Order.State != "CANCELLED" {
		t.Fatal(v, e)
	}
	if _, e = s.Change(ctx, base.Order.ID, "modify", ch); e != nil || a.writes != 3 {
		t.Fatal(e, a.writes)
	}
	ch.Price += 5
	if _, e = s.Change(ctx, base.Order.ID, "modify", ch); e != Conflict {
		t.Fatal(e)
	}
	if _, e = s.Change(ctx, base.Order.ID, "cancel", Change{Version: 1, Client: "late"}); e != Conflict {
		t.Fatal(e)
	}
}
func TestRestartUnknownAndLateReports(t *testing.T) {
	dir := t.TempDir()
	j, s := fixture(t, dir)
	ctx := context.Background()
	if _, e := OpenFile(dir, "fixture"); e == nil {
		t.Fatal("second writer acquired journal")
	}
	a := s.adapters["upstox"].(*fixtureAdapter)
	a.loseReply = true
	v, e := s.Place(ctx, sample())
	if e != Unknown || v.Order.State != "UNKNOWN" {
		t.Fatal(v, e)
	}
	j.Close()
	f, e := os.OpenFile(filepath.Join(dir, "fixture", "journal.jsonl"), os.O_APPEND|os.O_WRONLY, 0)
	if e != nil {
		t.Fatal(e)
	}
	f.WriteString("{")
	f.Close()
	j, s = fixture(t, dir)
	defer j.Close()
	if _, e = s.Place(ctx, sample()); e != Unknown || s.adapters["upstox"].(*fixtureAdapter).writes != 0 {
		t.Fatal(e)
	}
	v, e = s.Reconcile(ctx, v.Order.ID)
	if e != nil || v.Order.State != "ACCEPTED" {
		t.Fatal(e)
	}
	now := v.Order.Observed.Add(time.Second)
	filled := int64(3)
	r := Report{Version: 1, OrderID: v.Order.ID, BrokerID: v.Order.BrokerID, State: "PARTIAL", Filled: &filled, Observed: now}
	v, e = s.FixtureReport(r)
	if e != nil {
		t.Fatal(e)
	}
	if dup, e := s.FixtureReport(r); e != nil || dup.Cursor != v.Cursor {
		t.Fatal(dup, e)
	}
	if late, e := s.Reconcile(ctx, v.Order.ID); e != nil || late.Order.State != "PARTIAL" {
		t.Fatal(late, e)
	}
	filled = 11
	if _, e = s.FixtureReport(r); e != Invalid {
		t.Fatal(e)
	}
}
func TestCrashBeforeWriteCannotUseOldReceipt(t *testing.T) {
	dir := t.TempDir()
	j, s := fixture(t, dir)
	ctx := context.Background()
	v, e := s.Place(ctx, sample())
	if e != nil {
		t.Fatal(e)
	}
	c := v.Command
	c.Action = "modify"
	c.Client = "new"
	c.Intent.Qty = 20
	o := v.Order
	o.State = "UNKNOWN"
	if _, e = s.record(c, o, "intent_journal", Unknown); e != Unknown {
		t.Fatal(e)
	}
	j.Close()
	j, s = fixture(t, dir)
	defer j.Close()
	if v, e = s.Reconcile(ctx, o.ID); e != Unavailable || v.Order.State != "UNKNOWN" {
		t.Fatal(v, e)
	}
	if _, e = s.Change(ctx, o.ID, "modify", Change{1, c.Client, 20, c.Intent.Price}); e != Unknown {
		t.Fatal(e)
	}
}

type failingJournal struct {
	Journal
	fail bool
}

func (j *failingJournal) Append(r Record) error {
	if j.fail {
		return errors.New("disk full")
	}
	return j.Journal.Append(r)
}
func TestFailedAppendStopsDispatch(t *testing.T) {
	j, e := OpenFile(t.TempDir(), "fixture")
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	s, e := New(&failingJournal{j, true}, Options{Mode: "fixture", Catalog: FixtureCatalog()})
	if e != nil {
		t.Fatal(e)
	}
	if _, e = s.Place(context.Background(), sample()); e != Unavailable || !s.broken || s.adapters["upstox"].(*fixtureAdapter).writes != 0 {
		t.Fatal(e)
	}
}
func TestPostgresReplay(t *testing.T) {
	dsn := os.Getenv("MBTG_TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("run make postgres-test with a disposable database")
	}
	// The runner provisions an empty, isolated database. Refuse pre-existing data.
	open := func() (Journal, *Service) {
		j, e := OpenPostgres(dsn, "fixture")
		if e != nil {
			t.Fatal(e)
		}
		s, e := New(j, Options{Mode: "fixture", Catalog: FixtureCatalog()})
		if e != nil {
			t.Fatal(e)
		}
		return j, s
	}
	j, s := open()
	if len(s.events) > 0 {
		j.Close()
		t.Fatal("expected a fresh disposable database")
	}
	if second, e := OpenPostgres(dsn, "fixture"); e == nil {
		second.Close()
		t.Fatal("second writer acquired database lock")
	}
	ctx := context.Background()
	s.adapters["upstox"].(*fixtureAdapter).loseReply = true
	v, e := s.Place(ctx, sample())
	if e != Unknown {
		t.Fatal(v, e)
	}
	j.Close()
	j, s = open()
	defer j.Close()
	v, e = s.Reconcile(ctx, v.Order.ID)
	if e != nil || v.Order.State != "ACCEPTED" || v.Cursor != 2 {
		t.Fatal(v, e)
	}
}

func TestInvalidCommittedJournalFailsClosed(t *testing.T) {
	dir := t.TempDir()
	j, s := fixture(t, dir)
	if _, e := s.Place(context.Background(), sample()); e != nil {
		t.Fatal(e)
	}
	j.Close()
	path := filepath.Join(dir, "fixture", "journal.jsonl")
	f, e := os.OpenFile(path, os.O_APPEND|os.O_WRONLY, 0)
	if e != nil {
		t.Fatal(e)
	}
	if _, e = f.WriteString("{wrong}\n"); e != nil {
		t.Fatal(e)
	}
	f.Close()
	j, e = OpenFile(dir, "fixture")
	if e != nil {
		t.Fatal(e)
	}
	defer j.Close()
	if _, e = New(j, Options{Mode: "fixture", Catalog: FixtureCatalog()}); e == nil {
		t.Fatal("corrupt committed record accepted")
	}
}

type dropAckJournal struct{ Journal }

func (j dropAckJournal) Append(r Record) error {
	if r.Event != nil && r.Event.Source == "synthetic" {
		return errors.New("ack commit unavailable")
	}
	return j.Journal.Append(r)
}
func TestFailedAckCommitIsUnknown(t *testing.T) {
	dir := t.TempDir()
	j, e := OpenFile(dir, "fixture")
	if e != nil {
		t.Fatal(e)
	}
	s, e := New(dropAckJournal{j}, Options{Mode: "fixture", Catalog: FixtureCatalog()})
	if e != nil {
		t.Fatal(e)
	}
	ctx := context.Background()
	v, e := s.Place(ctx, sample())
	if e != Unknown || v.Order.State != "UNKNOWN" || !s.broken {
		t.Fatal(v, e)
	}
	j.Close()
	j, s = fixture(t, dir)
	defer j.Close()
	if v, e = s.Reconcile(ctx, v.Order.ID); e != nil || v.Order.State != "ACCEPTED" {
		t.Fatal(v, e)
	}
}
