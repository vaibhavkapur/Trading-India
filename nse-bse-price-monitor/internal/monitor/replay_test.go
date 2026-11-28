package monitor

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"os"
	"reflect"
	"slices"
	"testing"
	"testing/iotest"
	"time"
)

func fixtures(t testing.TB) (Config, []Quote) {
	t.Helper()
	read := func(name string) []byte {
		b, e := os.ReadFile("../../fixtures/" + name)
		if e != nil {
			t.Fatal(e)
		}
		return b
	}
	var c Config
	if err := Decode(read("config.json"), &c); err != nil {
		t.Fatal(err)
	}
	var quotes []Quote
	for _, line := range bytes.Split(bytes.TrimSpace(read("quotes.jsonl")), []byte("\n")) {
		var q Quote
		if err := Decode(line, &q); err != nil {
			t.Fatal(err)
		}
		quotes = append(quotes, q)
	}
	return c, quotes
}
func encoded(t testing.TB, qs []Quote) []byte {
	t.Helper()
	var b bytes.Buffer
	for _, q := range qs {
		if err := json.NewEncoder(&b).Encode(q); err != nil {
			t.Fatal(err)
		}
	}
	return b.Bytes()
}
func replay(t testing.TB, c Config, qs []Quote) *Report {
	t.Helper()
	r, err := Replay(context.Background(), c, bytes.NewReader(encoded(t, qs)))
	if err != nil {
		t.Fatal(err)
	}
	return r
}
func number(x int64) *int64 { return &x }
func TestFixtureScenario(t *testing.T) {
	c, qs := fixtures(t)
	r := replay(t, c, qs)
	if r.Stats.Rows != 12 || r.Stats.Joins != 4 || len(r.Events) != 8 || r.Stats.PositiveNet != 2 || r.Stats.CostReversals != 1 || r.Status != "partial" {
		t.Fatalf("summary: %+v", r.Stats)
	}
	d := r.Events[0]
	if d.Quantity != 40 || d.Gross != 200 || d.Net != -201 || d.Buy.Fee != 200 || d.Sell.Fee != 201 || d.AgeMS != 55 || d.SkewMS != 50 {
		t.Fatal(d)
	}
	if !slices.Contains(d.Flags, "inventory_insufficient") || !slices.Contains(d.Flags, "short_sale_unverified") || !slices.Contains(d.Flags, "settlement_unverified") || !slices.Contains(r.Events[1].Flags, "inventory_unknown") {
		t.Fatal("missing feasibility flags")
	}
	if r.Events[6].Gross >= 0 || r.Events[7].Gross >= 0 || *qs[11].Last == *qs[10].Last {
		t.Fatal("LTP difference counted as executable")
	}
	if *r.Durations != (Distribution{1, 30, 30, 30}) || *r.Liquidity != (Distribution{8, 40, 40, 80}) {
		t.Fatal(r.Durations, r.Liquidity)
	}
	reasons := map[Code]int{"awaiting_counterpart": 2, "crossed_quote": 1, "isin_mismatch": 1, "non_equivalent_series": 1, Capability: 1, Stale: 1, "unaligned_quotes": 1}
	if !reflect.DeepEqual(r.Stats.Codes, reasons) {
		t.Fatal(r.Stats.Codes)
	}
	if !reflect.DeepEqual(r, replay(t, c, qs)) {
		t.Fatal("replay changed")
	}
}
func TestTimeBoundaries(t *testing.T) {
	for _, tc := range []struct {
		name      string
		skew, age time.Duration
		reason    Code
	}{
		{"inclusive", 100 * time.Millisecond, 500 * time.Millisecond, ""},
		{"skew excess", 100*time.Millisecond + 1, 500 * time.Millisecond, "unaligned_quotes"},
		{"old counterpart", 100 * time.Millisecond, 500*time.Millisecond + 1, Stale},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c, qs := fixtures(t)
			q := &qs[1]
			q.Exchange = qs[0].Exchange.Add(tc.skew)
			q.Ingest = qs[0].Exchange.Add(tc.age)
			q.Receive = q.Ingest
			r := replay(t, c, qs[:2])
			if tc.reason == "" {
				if r.Stats.Joins != 1 {
					t.Fatal(r.Diagnostics)
				}
			} else if r.Stats.Codes[tc.reason] != 1 || len(r.Events) != 0 {
				t.Fatal(r.Diagnostics)
			}
		})
	}
}
func TestNewBadBookInvalidatesOlderBook(t *testing.T) {
	for _, tc := range []struct {
		name   string
		change func(*Quote)
		code   Code
	}{
		{"crossed", func(q *Quote) { q.Bid = number(*q.Ask + 5) }, "crossed_quote"},
		{"LTP only", func(q *Quote) { q.Ask = nil }, Capability},
		{"series", func(q *Quote) { q.Series = "BE" }, "non_equivalent_series"},
		{"ISIN", func(q *Quote) { q.ISIN = "IN0000000029" }, "isin_mismatch"},
		{"missing exchange time", func(q *Quote) { q.Exchange = time.Time{} }, Invalid},
		{"off tick", func(q *Quote) { q.Bid = number(10001) }, Invalid},
		{"zero size", func(q *Quote) { q.BidSize = number(0) }, Invalid},
		{"inverted timestamps", func(q *Quote) { q.Receive = q.Ingest.Add(time.Second) }, Invalid},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c, qs := fixtures(t)
			tc.change(&qs[2])
			r := replay(t, c, qs[:4])
			if r.Stats.Codes[tc.code] != 1 || r.Stats.Joins != 1 || r.Diagnostics[len(r.Diagnostics)-1].Code != "awaiting_counterpart" {
				t.Fatal(r.Diagnostics)
			}
		})
	}
}
func TestOutOfOrderAndCoverage(t *testing.T) {
	c, qs := fixtures(t)
	qs[2].Exchange = qs[1].Exchange.Add(-time.Nanosecond)
	r := replay(t, c, qs[:4])
	if r.Stats.Codes["out_of_order"] != 1 || r.Events[2].Sell.QuoteID != qs[1].ID {
		t.Fatal(r.Diagnostics)
	}
	p := c.Pairs[0]
	p.NSE.ISIN = "IN0000000029"
	p.BSE.ISIN = p.NSE.ISIN
	p.BSE.ID = "590002"
	p.NSE.ID = "FIXBETA"
	c.Pairs = append(c.Pairs, p)
	r = replay(t, c, qs[:2])
	if len(r.Unmatched) != 1 || r.Unmatched[0].ISIN != p.NSE.ISIN || r.Status != "partial" {
		t.Fatal(r.Unmatched)
	}
}
func TestConfigContracts(t *testing.T) {
	cases := []struct {
		name   string
		change func(*Config)
		code   Code
	}{
		{"live", func(c *Config) { c.Mode = "live" }, Permission},
		{"version", func(c *Config) { c.Version = "other" }, Capability},
		{"fee version", func(c *Config) { c.Fees.Version = "other" }, Capability},
		{"zero tick", func(c *Config) { c.Pairs[0].NSE.Tick = 0 }, Invalid},
		{"series", func(c *Config) { c.Pairs[0].NSE.Series = "BE" }, "non_equivalent_series"},
		{"ISIN", func(c *Config) { c.Pairs[0].BSE.ISIN = "IN0000000029" }, "isin_mismatch"},
		{"duplicate", func(c *Config) { c.Pairs = append(c.Pairs, c.Pairs[0]) }, "ambiguous_mapping"},
		{"fee date", func(c *Config) { c.Fees.Date = "2025-01-01" }, Invalid},
		{"unknown fee", func(c *Config) { c.Fees.Buy = nil }, Invalid},
		{"unbounded size", func(c *Config) { c.Target = maxShares + 1 }, Invalid},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			c, _ := fixtures(t)
			tc.change(&c)
			if err := c.Validate(); !errors.Is(err, tc.code) {
				t.Fatal(err)
			}
		})
	}
}
func TestEnvelopeFailures(t *testing.T) {
	for _, tc := range []struct {
		name   string
		change func(*Quote)
		code   Code
	}{
		{"source", func(q *Quote) { q.Source = "other" }, Permission},
		{"mode", func(q *Quote) { q.Mode = "live" }, Permission},
		{"version", func(q *Quote) { q.Version = "monitor.venue_quote/v2" }, Capability},
		{"duplicate", func(q *Quote) { q.ID = "q01" }, Invalid},
		{"ingest clock", func(q *Quote) { q.Ingest = q.Ingest.Add(-time.Hour) }, Invalid},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c, qs := fixtures(t)
			tc.change(&qs[1])
			_, err := Replay(context.Background(), c, bytes.NewReader(encoded(t, qs[:2])))
			if !errors.Is(err, tc.code) {
				t.Fatal(err)
			}
		})
	}
}
func TestPartialReadAndCancellation(t *testing.T) {
	c, qs := fixtures(t)
	_, err := Replay(context.Background(), c, iotest.ErrReader(errors.New("private source failure")))
	if !errors.Is(err, Unavailable) {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	_, err = Replay(ctx, c, bytes.NewReader(encoded(t, qs)))
	if !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
}
func TestExtremeAndZeroFees(t *testing.T) {
	if fee(maxPrice*maxShares, 1000) != 100_000_000_000_000 || fee(1, 1) != 1 || fee(1, 0) != 0 {
		t.Fatal("fee rounding or overflow")
	}
	c, qs := fixtures(t)
	c.Fees.Buy = number(0)
	c.Fees.Sell = number(0)
	c.Target = 1
	c.Pairs[0].BSE.Inventory = number(1)
	d := replay(t, c, qs[:2]).Events[0]
	if d.Gross != 5 || d.Net != 5 || d.Quantity != 1 || !slices.Contains(d.Flags, "inventory_covers_size") {
		t.Fatal(d)
	}
}

func TestMappingCheckDigit(t *testing.T) {
	c, _ := fixtures(t)
	c.Pairs[0].NSE.ISIN = "IN0000000010"
	c.Pairs[0].BSE.ISIN = c.Pairs[0].NSE.ISIN
	if !errors.Is(c.Validate(), Code("isin_mismatch")) {
		t.Fatal("invalid ISIN check digit accepted")
	}
}

func TestExpiredObservationSplitsSpan(t *testing.T) {
	var s span
	var durations []int64
	now := time.Unix(0, 0)
	for _, elapsed := range []time.Duration{0, 10 * time.Millisecond, 200 * time.Millisecond} {
		at := now.Add(elapsed)
		s.observe(Discrepancy{Net: 1, Observed: at}, at.Add(50*time.Millisecond), &durations)
	}
	s.finish(&durations)
	if !slices.Equal(durations, []int64{10, 0}) {
		t.Fatal(durations)
	}
}

func TestWrongDateAndStaleArrival(t *testing.T) {
	c, qs := fixtures(t)
	q := qs[0]
	q.Ingest = q.Exchange.Add(501 * time.Millisecond)
	if code := q.check(c.Pairs[0].NSE, c); code != Stale {
		t.Fatal(code)
	}
	q.Ingest = q.Ingest.AddDate(0, 0, 1)
	if code := q.check(c.Pairs[0].NSE, c); code != "outside_session_date" {
		t.Fatal(code)
	}
}
