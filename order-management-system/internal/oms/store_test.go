package oms

import (
	"context"
	"crypto/rand"
	"database/sql"
	"encoding/hex"
	"net/url"
	"os"
	"path/filepath"
	"reflect"
	"sync"
	"testing"
)

var ctx = context.Background()

func local(t *testing.T) (*Store, string) {
	t.Helper()
	file := filepath.Join(t.TempDir(), "fixture.db")
	s, e := Open(ctx, file, "")
	if e != nil {
		t.Fatal(e)
	}
	t.Cleanup(func() { s.Close() })
	return s, file
}
func submit(t *testing.T, s *Store, c Command) Order {
	t.Helper()
	o, e := s.Submit(ctx, c)
	if e != nil {
		t.Fatal(e)
	}
	return o
}
func ingest(t *testing.T, s *Store, b Evidence) Order {
	t.Helper()
	o, e := s.Ingest(ctx, b)
	if e != nil {
		t.Fatal(e)
	}
	return o
}
func dispatch(t *testing.T, s *Store) {
	t.Helper()
	ok, e := s.Dispatch(ctx)
	if !ok || e != nil {
		t.Fatal(ok, e)
	}
}
func checkDemo(t *testing.T, s *Store) {
	t.Helper()
	r, e := Demo(ctx, s)
	if e != nil {
		t.Fatal(e)
	}
	if !r.ReplayIdentical || len(r.Orders) != 5 || len(r.Outbox) != 1 || r.Outbox[0].State != "uncertain" {
		t.Fatal(r)
	}
	a, b, c, d, f := r.Orders[0], r.Orders[1], r.Orders[2], r.Orders[3], r.Orders[4]
	if a.Status != "CANCELED" || a.Confirmed != 5 || a.Revision != 5 || *a.Cumulative != 5 {
		t.Fatal("partial then cancel or fill de-duplication", a)
	}
	if b.Status != "COMPLETE" || b.Confirmed != 20 || b.Pending != nil {
		t.Fatal("cancel/fill race", b)
	}
	if c.Status != "PARTIAL" || c.Confirmed != 10 || c.Quantity != 30 || c.Price != 12510 {
		t.Fatal("amended terms", c)
	}
	if d.Status != "UNKNOWN" || d.Cumulative != nil || d.BrokerOrderID != "SYNTH-104" {
		t.Fatal("missing evidence", d)
	}
	if f.Status != "REJECTED" || f.Confirmed != 0 {
		t.Fatal("rejection", f)
	}
	b4 := snapshot(d.ID, 2, "OPEN", 0)
	b4.RequestID = d.Pending.ID
	fixed := ingest(t, s, b4)
	if fixed.Issue != "" || fixed.Pending != nil {
		t.Fatal(fixed)
	}
	work, e := s.Outstanding(ctx)
	if e != nil || len(work) != 0 {
		t.Fatal(work, e)
	}
}
func TestLifecycleRestart(t *testing.T) {
	s, file := local(t)
	checkDemo(t, s)
	before, e := s.Orders(ctx)
	if e != nil {
		t.Fatal(e)
	}
	s.Close()
	reopened, e := Open(ctx, file, "")
	if e != nil {
		t.Fatal(e)
	}
	defer reopened.Close()
	if _, e = reopened.db.Exec("DELETE FROM oms_orders"); e != nil {
		t.Fatal(e)
	}
	if _, e = reopened.Replay(ctx, false); e != Conflict {
		t.Fatal(e)
	}
	if _, e = reopened.Replay(ctx, true); e != nil {
		t.Fatal(e)
	}
	after, e := reopened.Orders(ctx)
	if e != nil || !reflect.DeepEqual(before, after) {
		t.Fatal("rebuilt views differ", e)
	}
}
func testConcurrency(t *testing.T, s *Store) {
	t.Helper()
	c := place("race")
	first := submit(t, s, c)
	again := submit(t, s, c)
	if again.Revision != first.Revision {
		t.Fatal("duplicate command")
	}
	c.Order.Price += 10
	if _, e := s.Submit(ctx, c); e != Conflict {
		t.Fatal(e)
	}
	dispatch(t, s)
	o, e := s.Get(ctx, "race")
	if e != nil {
		t.Fatal(e)
	}
	changes := []Command{{Version: 1, ID: "amend", OrderID: o.ID, Action: "amend", Expected: o.Revision, Amend: &Terms{10, 12510}}, {Version: 1, ID: "cancel", OrderID: o.ID, Action: "cancel", Expected: o.Revision}}
	wg := sync.WaitGroup{}
	errors := make(chan error, 2)
	for _, c := range changes {
		wg.Add(1)
		go func() { defer wg.Done(); _, e := s.Submit(ctx, c); errors <- e }()
	}
	wg.Wait()
	close(errors)
	conflicts := 0
	for e := range errors {
		if e == Conflict {
			conflicts++
		} else if e != nil {
			t.Fatal(e)
		}
	}
	if conflicts != 1 {
		t.Fatal("lost optimistic concurrency")
	}
	work, e := s.Outstanding(ctx)
	if e != nil || len(work) != 1 {
		t.Fatal(work, e)
	}
}
func TestConcurrency(t *testing.T) { s, _ := local(t); testConcurrency(t, s) }
func TestClaimCrash(t *testing.T) {
	s, file := local(t)
	c := place("lost")
	submit(t, s, c)
	if job, e := s.Claim(ctx); job == nil || e != nil {
		t.Fatal(e)
	}
	s.Close()
	s, e := Open(ctx, file, "")
	if e != nil {
		t.Fatal(e)
	}
	defer s.Close()
	if ok, e := s.Dispatch(ctx); ok || e != nil {
		t.Fatal("retried ambiguous write", e)
	}
	w, e := s.Outstanding(ctx)
	if e != nil || len(w) != 1 || w[0].State != "claimed" {
		t.Fatal(w, e)
	}
	b := snapshot("lost", 1, "OPEN", 0)
	b.RequestID = c.ID
	o := ingest(t, s, b)
	if o.Status != "OPEN" || o.Pending != nil {
		t.Fatal(o)
	}
}
func TestContradictionsAndAmendRace(t *testing.T) {
	s, _ := local(t)
	c := place("changes")
	submit(t, s, c)
	dispatch(t, s)
	a := Command{Version: 1, ID: "amend", OrderID: c.OrderID, Expected: 2, Action: "amend", Amend: &Terms{10, 12510}}
	submit(t, s, a)
	b := snapshot(c.OrderID, 2, "PARTIAL", 15)
	b.Fill = &Fill{"exec", 15, 12500}
	o := ingest(t, s, b)
	if o.Pending == nil || o.Quantity != 20 {
		t.Fatal(o)
	}
	dispatch(t, s)
	o, e := s.Get(ctx, c.OrderID)
	if e != nil || o.Pending != nil || o.Quantity != 20 || o.Confirmed != 15 {
		t.Fatal(o, e)
	}
	duplicate := ingest(t, s, b)
	if duplicate.Revision != o.Revision {
		t.Fatal(duplicate)
	}
	b.ID = "altered"
	b.Sequence = 4
	b.Fill.Price = 12510
	o = ingest(t, s, b)
	if o.Issue != "conflicting_fill_identity" || o.Confirmed != 15 || o.BrokerSequence != 4 {
		t.Fatal(o)
	}
	stale := snapshot(c.OrderID, 3, "OPEN", 0)
	if _, e := s.Ingest(ctx, stale); e != Stale {
		t.Fatal(e)
	}
	bad := snapshot(c.OrderID, 5, "PARTIAL", 5)
	o = ingest(t, s, bad)
	if o.Issue == "" || o.Cumulative != nil {
		t.Fatal(o)
	}
	good := snapshot(c.OrderID, 6, "CANCELED", 15)
	o = ingest(t, s, good)
	if o.Status != "CANCELED" || o.Issue != "" {
		t.Fatal(o)
	}
	late := snapshot(c.OrderID, 7, "COMPLETE", 20)
	o = ingest(t, s, late)
	if o.Status != "COMPLETE" || o.Confirmed != 20 {
		t.Fatal(o)
	}
}
func TestOutboxRollback(t *testing.T) {
	s, _ := local(t)
	_, e := s.db.Exec("CREATE TRIGGER stop_outbox BEFORE INSERT ON oms_outbox BEGIN SELECT RAISE(ABORT, 'fixture fault'); END")
	if e != nil {
		t.Fatal(e)
	}
	c := place("atomic")
	if _, e = s.Submit(ctx, c); e == nil {
		t.Fatal("fault missed")
	}
	for _, table := range []string{"oms_orders", "oms_journal", "oms_outbox", "oms_receipts"} {
		var n int
		if e = s.db.QueryRow("SELECT count(*) FROM " + table).Scan(&n); e != nil || n != 0 {
			t.Fatal(table, n, e)
		}
	}
	if _, e = s.db.Exec("DROP TRIGGER stop_outbox"); e != nil {
		t.Fatal(e)
	}
	submit(t, s, c)
}
func TestPostgres(t *testing.T) {
	dsn := os.Getenv("OMS_TEST_POSTGRES_URL")
	if dsn == "" {
		t.Skip("set OMS_TEST_POSTGRES_URL for PostgreSQL integration")
	}
	db, e := sql.Open("postgres", dsn)
	if e != nil {
		t.Fatal(e)
	}
	defer db.Close()
	var nonce [8]byte
	if _, e = rand.Read(nonce[:]); e != nil {
		t.Fatal(e)
	}
	schema := "oms_test_" + hex.EncodeToString(nonce[:])
	if _, e = db.Exec("CREATE SCHEMA " + schema); e != nil {
		t.Fatal(e)
	}
	defer func() {
		if _, e := db.Exec("DROP SCHEMA " + schema + " CASCADE"); e != nil {
			t.Error(e)
		}
	}()
	u, e := url.Parse(dsn)
	if e != nil {
		t.Fatal(e)
	}
	q := u.Query()
	q.Set("search_path", schema)
	u.RawQuery = q.Encode()
	s, e := Open(ctx, "", u.String())
	if e != nil {
		t.Fatal(e)
	}
	defer s.Close()
	checkDemo(t, s)
	testConcurrency(t, s)
	checkBasket(t, s)
	if _, e = s.Replay(ctx, false); e != nil {
		t.Fatal(e)
	}
}

func TestRecoveryPreservesViewWhenJournalIsTruncated(t *testing.T) {
	s, _ := local(t)
	c := place("truncated")
	submit(t, s, c)
	dispatch(t, s)
	if _, err := s.db.Exec("DELETE FROM oms_journal WHERE oid=$1 AND seq=2", c.OrderID); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Replay(ctx, true); err != Conflict {
		t.Fatal(err)
	}
	o, err := s.Get(ctx, c.OrderID)
	if err != nil || o.Status != "OPEN" || o.Revision != 2 {
		t.Fatal(o, err)
	}
}
