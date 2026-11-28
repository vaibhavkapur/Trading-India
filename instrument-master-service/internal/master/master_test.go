package master

import (
	"context"
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

var clock = time.Date(2026, 11, 28, 3, 0, 0, 0, time.UTC)

func fixture(day string) string {
	return filepath.Join("..", "..", "fixtures", "2026-11-"+day, "manifest.json")
}
func snapshot(t *testing.T, day string) Snapshot {
	t.Helper()
	s, e := Load(fixture(day), clock)
	if e != nil {
		t.Fatal(e)
	}
	return s
}
func assertCode(t *testing.T, err error, code string) {
	t.Helper()
	if err == nil || Code(err) != code {
		t.Fatalf("got %v; want %s", err, code)
	}
}
func TestDomain(t *testing.T) {
	good := raw{exchange: "NSE", kind: "EQ", series: "EQ", symbol: "PINE", token: "007", tick: "000.0500", lot: "1"}
	r, e := normalize("dhan", good)
	if e != nil || r.Instrument.Spec.Tick != "0.05" || r.Instrument.ISIN != "" || r.Token != "007" {
		t.Fatal(r, e)
	}
	for _, v := range []string{"", "-1", "0.000", "NaN", "1e-5", "0.123456789", "1234567890123"} {
		r := good
		r.tick = v
		if _, e := normalize("dhan", r); e == nil {
			t.Errorf("accepted tick %q", v)
		}
	}
	for _, v := range []string{"", "0", "-1", "1.25", "9223372036854775808"} {
		r := good
		r.lot = v
		if _, e := normalize("dhan", r); e == nil {
			t.Errorf("accepted lot %q", v)
		}
	}
	for _, v := range []string{"1.00001", "5.00", "0.01"} {
		got, e := decimal(v, 2)
		want := map[string]string{"1.00001": "0.0100001", "5.00": "0.05", "0.01": "0.0001"}[v]
		if e != nil || got != want {
			t.Fatal(v, got, e)
		}
	}
	if ValidDate("2026-02-29") || ValidDate("0000-04-09") || !ValidDate("2024-02-29") {
		t.Fatal("date validation")
	}
	if Today(time.Date(2026, 11, 26, 18, 30, 0, 0, time.UTC)) != "2026-11-27" {
		t.Fatal("IST date rollover")
	}
	i := r.Instrument
	base := i.key()
	i.Series = "BE"
	if i.key() == base {
		t.Fatal("series collision")
	}
}
func TestBrokerContracts(t *testing.T) {
	s := snapshot(t, "20")
	if len(s.Rows) != 22 {
		t.Fatal(len(s.Rows))
	}
	// Same-venue cash listed by all four sources normalizes to identical units and ID.
	result, e := Lookup([]Snapshot{s}, Query{AsOf: s.Effective, Symbol: "LOTUSFIX", Exchange: "NSE"})
	if e != nil || len(result.Mappings) != 4 || result.Candidates[0].Spec != (Spec{"0.05", 1}) {
		t.Fatal(result, e)
	}
	ids := map[string]bool{}
	for _, r := range s.Rows {
		if r.Instrument.Symbol == "FIXINDEX" {
			ids[r.Instrument.ID] = true
			if r.Instrument.Segment == "OPT" && r.Instrument.Strike != "100" {
				t.Fatal(r)
			}
		}
	}
	if len(ids) != 3 {
		t.Fatal(ids)
	}
	_, e = parse("upstox", []byte(`[{"exchange":"NSE","segment":"NSE_FO","instrument_type":"CE"}]`))
	assertCode(t, e, "UNSUPPORTED_CAPABILITY")
	for _, tc := range []struct{ broker, data string }{{"upstox", "[{}"}, {"zerodha", "instrument_token,tradingsymbol\n"}, {"groww", "exchange,exchange\n"}, {"dhan", strings.Join(headers["dhan"], ",") + "\nNSE,E\n"}} {
		_, e := parse(tc.broker, []byte(tc.data))
		assertCode(t, e, "INVALID_INPUT")
	}
	// Missing identity cannot pick between two distinct ISINs on the same venue.
	rows := []Row{s.Rows[0], s.Rows[0], s.Rows[0]}
	rows[1].Instrument.ISIN = "IN0000000092"
	rows[2].Instrument.ISIN = ""
	assertCode(t, reconcile(rows), "INVALID_INPUT")
	rows = []Row{s.Rows[0], s.Rows[0]}
	rows[1].Broker = "groww"
	rows[1].Instrument.Spec.Tick = "9"
	assertCode(t, reconcile(rows), "INVALID_INPUT")
	rows = []Row{s.Rows[0], s.Rows[0]}
	assertCode(t, reconcile(rows), "INVALID_INPUT")
}
func TestPointInTime(t *testing.T) {
	h := []Snapshot{snapshot(t, "20"), snapshot(t, "27")}
	lookup := func(day, broker, token string) Result {
		t.Helper()
		r, e := Lookup(h, Query{AsOf: "2026-11-" + day, Broker: broker, Token: token})
		if e != nil {
			t.Fatal(e)
		}
		return r
	}
	old := lookup("26", "zerodha", "77")
	newer := lookup("27", "zerodha", "77")
	if old.Candidates[0].Symbol != "OLDFIX" || newer.Candidates[0].Symbol != "NEWFIX" || old.Candidates[0].ID == newer.Candidates[0].ID || *old.Mappings[0].ValidTo != h[1].Effective || newer.Mappings[0].ValidTo != nil {
		t.Fatal(old, newer)
	}
	rename := lookup("27", "zerodha", "43")
	before := lookup("20", "zerodha", "43")
	if rename.Candidates[0].ID != before.Candidates[0].ID || rename.Candidates[0].Symbol != "CEDARNEW" || rename.Candidates[0].Spec.Tick != "0.01" || rename.Mappings[0].ValidFrom != h[0].Effective {
		t.Fatal(rename)
	}
	expired := lookup("24", "zerodha", "92")
	if *expired.Mappings[0].ValidTo != "2026-11-25" {
		t.Fatal(expired)
	}
	for _, q := range []Query{{AsOf: "2026-11-25", Broker: "zerodha", Token: "92"}, {AsOf: "2026-11-27", Symbol: "OLDFIX"}, {AsOf: "2026-11-19", Symbol: "LOTUSFIX"}, {AsOf: "2026-11-27", Symbol: "CEDARFIX"}} {
		_, e := Lookup(h, q)
		assertCode(t, e, "NOT_FOUND")
	}
	r, e := Lookup(h, Query{AsOf: h[1].Effective, Symbol: "LOTUSFIX"})
	assertCode(t, e, "AMBIGUOUS_LOOKUP")
	if len(r.Candidates) != 2 || r.Candidates[0].Exchange != "BSE" || r.Candidates[1].Exchange != "NSE" || r.Candidates[0].ID == r.Candidates[1].ID {
		t.Fatal(r)
	}
}
func TestIntegrationJournal(t *testing.T) {
	ctx := context.Background()
	dir := t.TempDir()
	j := FileJournal(dir)
	s1, s2 := snapshot(t, "20"), snapshot(t, "27")
	d, e := Refresh(ctx, j, s1, false, "")
	if e != nil || len(d.Changes) != 22 {
		t.Fatal(d, e)
	}
	var wg sync.WaitGroup
	statuses := make(chan string, 8)
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			r, e := Refresh(ctx, j, s1, true, d.ReviewID)
			if e != nil {
				t.Error(e)
				return
			}
			statuses <- r.Status
		}()
	}
	wg.Wait()
	close(statuses)
	applied := 0
	for s := range statuses {
		if s == "applied" {
			applied++
		}
	}
	if applied != 1 {
		t.Fatal(applied)
	}
	reviewed, e := Refresh(ctx, j, s2, false, "")
	if e != nil {
		t.Fatal(e)
	}
	_, e = Refresh(ctx, j, s2, true, d.ReviewID)
	assertCode(t, e, "STALE_INPUT")
	d, e = Refresh(ctx, j, s2, true, reviewed.ReviewID)
	if e != nil || !slices.ContainsFunc(d.Changes, func(c Change) bool { return c.Kind == "reassigned" && c.Token == "77" }) {
		t.Fatal(d, e)
	}
	d, e = Refresh(ctx, j, s1, true, "")
	if e != nil || d.Status != "unchanged" {
		t.Fatal(d, e)
	}
	s1.Revision = "different"
	_, e = Refresh(ctx, j, s1, true, "")
	assertCode(t, e, "STALE_INPUT")
	h, e := FileJournal(dir).History(ctx)
	if e != nil || len(h) != 2 || h[1].Revision != s2.Revision {
		t.Fatal(h, e)
	}
	if e = os.WriteFile(filepath.Join(dir, "000000000002.snapshot"), []byte("{}"), 0600); e != nil {
		t.Fatal(e)
	}
	_, e = j.History(ctx)
	assertCode(t, e, "SOURCE_UNAVAILABLE")
}
func TestIntegrationBadInputs(t *testing.T) {
	dir := t.TempDir()
	base := snapshot(t, "20")
	path := filepath.Join(dir, "manifest.json")
	write := func(p string, b []byte) {
		t.Helper()
		if e := os.WriteFile(p, b, 0600); e != nil {
			t.Fatal(e)
		}
	}
	manifest := func(m Manifest) { b, _ := json.Marshal(m); write(path, b) }
	m := base.Manifest
	manifest(m)
	_, e := Load(path, clock)
	assertCode(t, e, "SOURCE_UNAVAILABLE")
	for _, s := range base.Sources {
		b, e := os.ReadFile(filepath.Join(filepath.Dir(fixture("20")), s.File))
		if e != nil {
			t.Fatal(e)
		}
		write(filepath.Join(dir, s.File), b)
	}
	s, e := Load(path, clock)
	if e != nil || s.Revision != base.Revision {
		t.Fatal(e)
	}
	m.Sources[0].Observed = m.Sources[0].Observed.AddDate(0, 0, -1)
	manifest(m)
	_, e = Load(path, clock)
	assertCode(t, e, "STALE_INPUT")
	m = snapshot(t, "20").Manifest
	manifest(m)
	write(filepath.Join(dir, m.Sources[0].File), []byte("bad"))
	_, e = Load(path, clock)
	assertCode(t, e, "INVALID_INPUT")
	m.Sources = m.Sources[:3]
	manifest(m)
	_, e = Load(path, clock)
	assertCode(t, e, "INVALID_INPUT")
	m.Mode = "live"
	manifest(m)
	_, e = Load(path, clock)
	assertCode(t, e, "PERMISSION_DENIED")
}
func TestIntegrationHTTP(t *testing.T) {
	ctx := context.Background()
	j := FileJournal(t.TempDir())
	a := API{Journal: j, Now: func() time.Time { return clock }}
	get := func(method, path string, want int) map[string]any {
		t.Helper()
		w := httptest.NewRecorder()
		a.ServeHTTP(w, httptest.NewRequest(method, path, nil))
		if w.Code != want || w.Header().Get("X-Request-ID") == "" {
			t.Fatalf("%s: %d %s", path, w.Code, w.Body.String())
		}
		var data map[string]any
		if e := json.Unmarshal(w.Body.Bytes(), &data); e != nil || data["schema_version"] != float64(1) {
			t.Fatal(data, e)
		}
		return data
	}
	get("GET", "/health", 503)
	for _, day := range []string{"20", "27"} {
		if _, e := Refresh(ctx, j, snapshot(t, day), true, ""); e != nil {
			t.Fatal(e)
		}
	}
	get("GET", "/health", 200)
	get("GET", "/v1/instruments?symbol=LOTUSFIX", 409)
	get("GET", "/v1/mappings?broker=zerodha&token=77&as_of=2026-11-26", 200)
	get("GET", "/v1/instruments?symbol=LOTUSFIX&exchange=NSE&symbol=LOTUSFIX", 400)
	get("GET", "/v1/instruments?symbol=LOTUSFIX&as_of=bad", 400)
	get("GET", "/v1/instruments?foo=bar", 400)
	get("GET", "/v1/mappings?token=77", 400)
	get("POST", "/v1/mappings", 405)
	get("GET", "/v1/capabilities?broker=unknown", 422)
	get("GET", "/v1/capabilities", 200)
	r := get("GET", "/v1/instruments?symbol=cedarnew", 200)
	if r["as_of"] != "2026-11-28" {
		t.Fatal(r)
	}
	get("GET", "/v1/mappings?id=im1:NSE:CASH:EQ:isin-IN0000000029&broker=groww", 200)
	get("GET", "/v1/metrics", 200)
}

func TestVersionAndIDContracts(t *testing.T) {
	a, b := snapshot(t, "20"), snapshot(t, "27")
	for _, r := range a.Rows {
		if !validID(r.Instrument.ID) {
			t.Fatal(r.Instrument.ID)
		}
	}
	for _, id := range []string{"im1:", "im1:NSE:CASH:EQ:isin-IN0000000027", "im1:NSE:OPT:INDEX:sym-FIXINDEX:2026-11-24:100.0:CE"} {
		if validID(id) {
			t.Fatal(id)
		}
	}
	b.Sources[0].Version = a.Sources[0].Version
	_, e := Diff([]Snapshot{a}, b)
	assertCode(t, e, "INVALID_INPUT")
	_, e = Lookup([]Snapshot{a}, Query{AsOf: a.Effective, Broker: "dhan", Segment: "OPT", Symbol: "FIXINDEX"})
	assertCode(t, e, "UNSUPPORTED_CAPABILITY")
}
