package market

import (
	"testing"
	"time"
)

func TestDecimal(t *testing.T) {
	for s, want := range map[string]int64{"1.05": 105, "12": 1200, "0.0100": 1, "92233720368547758.07": 9223372036854775807} {
		if got, err := Decimal(s, 2); err != nil || got != want {
			t.Fatalf("%q: %d, %v", s, got, err)
		}
	}
	for _, s := range []string{"", "3.", "-1", "1.001", "1e2", "92233720368547758.08", "NaN"} {
		if _, err := Decimal(s, 2); err != Invalid {
			t.Fatalf("accepted %q", s)
		}
	}
}
func TestMappingEffectiveISTAndUnknowns(t *testing.T) {
	reg := Registry{"mda.instrument_map/v1", []Mapping{{"groww", "NSE:1", "NSE:CASH:ONE", "2026-01-01", "2026-02-01"}, {"groww", "NSE:1", "NSE:CASH:TWO", "2026-02-01", "2026-03-01"}}}
	if err := reg.Validate(); err != nil {
		t.Fatal(err)
	}
	at := time.Date(2026, 1, 31, 18, 30, 0, 0, time.UTC)
	q := Quote{Key: "NSE:1", Product: "ltp", Last: 12500}
	e, err := reg.Normalize("groww", q, at, at)
	if err != nil || e.Instrument != "NSE:CASH:TWO" || e.Exchange != nil || e.Sequence != nil || e.Depth != nil || e.Bid != nil {
		t.Fatal(e, err)
	}
	prior := at.Add(-time.Millisecond)
	q.Provider = &prior
	if e, err = reg.Normalize("groww", q, at, at); err != nil || e.Instrument != "NSE:CASH:ONE" {
		t.Fatal(e, err)
	}
	if _, err = reg.Normalize("groww", q, at, prior); err != Invalid {
		t.Fatal(err)
	}
	q.Key = "unknown"
	if _, err = reg.Normalize("groww", q, at, at); err != Unknown {
		t.Fatal(err)
	}
	reg.Mappings[0].Until = "2026-02-02"
	if reg.Validate() != Invalid {
		t.Fatal("overlap accepted")
	}
}
