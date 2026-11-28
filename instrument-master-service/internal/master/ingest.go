package master

import (
	"bytes"
	"encoding/csv"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"time"
)

type Source struct {
	Broker   string    `json:"broker"`
	Version  string    `json:"source_version"`
	File     string    `json:"file"`
	SHA      string    `json:"sha256"`
	Observed time.Time `json:"observed_at"`
}
type Manifest struct {
	Schema    int      `json:"schema_version"`
	Mode      string   `json:"mode"`
	Effective string   `json:"effective_date"`
	Sources   []Source `json:"sources"`
}
type Snapshot struct {
	Manifest
	Revision string    `json:"revision"`
	Ingested time.Time `json:"ingested_at"`
	Rows     []Row     `json:"rows"`
}

func decode(b []byte, v any) error {
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if e := d.Decode(v); e != nil {
		return invalid("invalid JSON or unknown field")
	}
	if d.Decode(new(any)) != io.EOF {
		return invalid("trailing JSON")
	}
	return nil
}

const maxBytes = 8 << 20

func read(root *os.Root, path string) ([]byte, error) {
	f, e := root.Open(path)
	if e != nil {
		return nil, fail("SOURCE_UNAVAILABLE", "required fixture file unavailable")
	}
	defer f.Close()
	info, e := f.Stat()
	if e != nil || !info.Mode().IsRegular() {
		return nil, invalid("regular file required")
	}
	b, e := io.ReadAll(io.LimitReader(f, maxBytes+1))
	if e != nil {
		return nil, fail("SOURCE_UNAVAILABLE", "file read failed")
	}
	if len(b) > maxBytes {
		return nil, invalid("source exceeds size limit")
	}
	return b, nil
}
func Load(path string, now time.Time) (Snapshot, error) {
	var s Snapshot
	root, e := os.OpenRoot(filepath.Dir(path))
	if e != nil {
		return s, fail("SOURCE_UNAVAILABLE", "manifest directory unavailable")
	}
	defer root.Close()
	b, e := read(root, filepath.Base(path))
	if e != nil {
		return s, e
	}
	if e = decode(b, &s.Manifest); e != nil {
		return s, e
	}
	if s.Mode != "fixture" {
		return s, fail("PERMISSION_DENIED", "fixture mode required")
	}
	if s.Schema != Version || !ValidDate(s.Effective) {
		return s, invalid("invalid manifest version or effective date")
	}
	if len(s.Sources) != len(Brokers) {
		return s, invalid("complete four-source snapshot required")
	}
	sort.Slice(s.Sources, func(i, j int) bool { return s.Sources[i].Broker < s.Sources[j].Broker })
	for n, src := range s.Sources {
		if src.Broker != Brokers[n] {
			return s, fail("UNSUPPORTED_CAPABILITY", "unknown, duplicate or missing broker")
		}
		if !tokenRE.MatchString(src.Version) || src.Observed.IsZero() || src.Observed.After(now) || filepath.Base(src.File) != src.File || src.File == "." || src.File == ".." {
			return s, invalid("invalid source metadata")
		}
		if Today(src.Observed) != s.Effective {
			return s, fail("STALE_INPUT", "source observation must cover its effective exchange day")
		}
		s.Sources[n].Observed = src.Observed.UTC()
		data, e := read(root, src.File)
		if e != nil {
			return s, e
		}
		if digest(data) != src.SHA {
			return s, invalid("checksum mismatch for " + src.Broker)
		}
		rows, e := parse(src.Broker, data)
		if e != nil {
			return s, fmt.Errorf("%s: %w", src.Broker, e)
		}
		if len(rows) == 0 {
			return s, invalid("empty broker snapshot")
		}
		for _, r := range rows {
			if r.Instrument.Expiry != "" && r.Instrument.Expiry < s.Effective {
				return s, invalid("snapshot contains already expired instrument")
			}
		}
		s.Rows = append(s.Rows, rows...)
	}
	if e := reconcile(s.Rows); e != nil {
		return s, e
	}
	canonical, _ := json.Marshal(s.Manifest)
	s.Revision = digest(canonical)
	s.Ingested = now.UTC()
	return s, nil
}
func reconcile(rows []Row) error {
	// Enrich rows missing an ISIN only with an unambiguous same-day venue/series match.
	type listing struct{ venue, series, symbol string }
	known := map[listing]map[string]bool{}
	for _, r := range rows {
		i := r.Instrument
		if i.Segment == "CASH" && i.ISIN != "" {
			k := listing{i.Exchange, i.Series, i.Symbol}
			if known[k] == nil {
				known[k] = map[string]bool{}
			}
			known[k][i.ISIN] = true
		}
	}
	specs := map[string]Instrument{}
	tokens := map[[2]string]bool{}
	reverse := map[[2]string]bool{}
	for n := range rows {
		r := &rows[n]
		i := &r.Instrument
		if i.ISIN == "" && i.Segment == "CASH" {
			ids := known[listing{i.Exchange, i.Series, i.Symbol}]
			if len(ids) > 1 {
				return invalid("ambiguous ISIN enrichment")
			}
			for id := range ids {
				i.ISIN = id
			}
		}
		i.ID = i.key()
		if prior, ok := specs[i.ID]; ok && prior != *i {
			return invalid("sources disagree on listing attributes")
		}
		specs[i.ID] = *i
		k := [2]string{r.Broker, r.Token}
		v := [2]string{r.Broker, i.ID}
		if tokens[k] || reverse[v] {
			return invalid("overlapping broker token or instrument mapping")
		}
		tokens[k] = true
		reverse[v] = true
	}
	sort.Slice(rows, func(i, j int) bool {
		if rows[i].Broker == rows[j].Broker {
			return rows[i].Token < rows[j].Token
		}
		return rows[i].Broker < rows[j].Broker
	})
	return nil
}

var headers = map[string][]string{
	"zerodha": strings.Fields("instrument_token tradingsymbol name expiry strike tick_size lot_size instrument_type segment exchange"),
	"groww":   strings.Fields("exchange exchange_token trading_symbol instrument_type segment series isin underlying_symbol expiry_date strike_price lot_size tick_size"),
	"dhan":    strings.Fields("EXCH_ID SEGMENT SECURITY_ID INSTRUMENT SYMBOL_NAME SERIES ISIN LOT_SIZE TICK_SIZE"),
}

func parse(broker string, b []byte) ([]Row, error) {
	if broker == "upstox" {
		return parseUpstox(b)
	}
	fields, ok := headers[broker]
	if !ok {
		return nil, fail("UNSUPPORTED_CAPABILITY", "unknown broker")
	}
	in := csv.NewReader(bytes.NewReader(b))
	header, e := in.Read()
	if e != nil {
		return nil, invalid("missing CSV header")
	}
	seen := map[string]bool{}
	for _, k := range header {
		if k == "" || seen[k] {
			return nil, invalid("duplicate or blank CSV header")
		}
		seen[k] = true
	}
	for _, k := range fields {
		if !seen[k] {
			return nil, invalid("missing CSV column " + k)
		}
	}
	var rows []Row
	for line := 2; ; line++ {
		values, e := in.Read()
		if e == io.EOF {
			break
		}
		if e != nil {
			return nil, invalid(fmt.Sprintf("malformed CSV at record %d", line))
		}
		m := map[string]string{}
		for j, k := range header {
			m[k] = values[j]
		}
		var r raw
		switch broker {
		case "zerodha":
			r = raw{
				exchange: m["exchange"], kind: m["instrument_type"],
				symbol: m["tradingsymbol"], token: m["instrument_token"],
				expiry: m["expiry"], strike: m["strike"],
				tick: m["tick_size"], lot: m["lot_size"],
				series: "EQ",
			}
			future := r.kind == "FUT" && m["segment"] == "NFO-FUT"
			option := (r.kind == "CE" || r.kind == "PE") && m["segment"] == "NFO-OPT"
			if r.exchange == "NFO" && (future || option) {
				r.exchange = "NSE"
				r.symbol = m["name"]
				r.series = "INDEX"
			} else if m["segment"] != r.exchange || r.kind != "EQ" {
				return nil, fail("UNSUPPORTED_CAPABILITY", "unsupported Kite segment/type")
			}
		case "groww":
			r = raw{
				exchange: m["exchange"], kind: m["instrument_type"],
				series: m["series"], isin: m["isin"],
				symbol: m["trading_symbol"], expiry: m["expiry_date"],
				strike: m["strike_price"], token: m["exchange_token"],
				tick: m["tick_size"], lot: m["lot_size"],
			}
			if m["segment"] == "FNO" && slices.Contains([]string{"CE", "PE", "FUT"}, r.kind) {
				r.series = "INDEX"
				r.symbol = m["underlying_symbol"]
			} else if m["segment"] != "CASH" || r.kind != "EQ" {
				return nil, fail("UNSUPPORTED_CAPABILITY", "unsupported Groww segment/type")
			}
		case "dhan":
			if m["SEGMENT"] != "E" || m["INSTRUMENT"] != "EQUITY" {
				return nil, fail("UNSUPPORTED_CAPABILITY", "Dhan fixture supports cash equities")
			}
			r = raw{
				exchange: m["EXCH_ID"], kind: "EQ",
				series: m["SERIES"], isin: m["ISIN"],
				symbol: m["SYMBOL_NAME"], token: m["SECURITY_ID"],
				tick: m["TICK_SIZE"], lot: m["LOT_SIZE"],
			}
		}
		row, e := normalize(broker, r)
		if e != nil {
			return nil, fmt.Errorf("record %d: %w", line, e)
		}
		rows = append(rows, row)
	}
	return rows, nil
}

func parseUpstox(b []byte) ([]Row, error) {
	// Ignore additive provider fields. Numeric tokens retain their exact JSON text.
	var items []struct {
		Exchange string      `json:"exchange"`
		Segment  string      `json:"segment"`
		Kind     string      `json:"instrument_type"`
		Symbol   string      `json:"trading_symbol"`
		ISIN     string      `json:"isin"`
		Token    string      `json:"instrument_key"`
		Tick     json.Number `json:"tick_size"`
		Lot      json.Number `json:"lot_size"`
	}
	if e := json.Unmarshal(b, &items); e != nil {
		return nil, invalid("invalid Upstox JSON array")
	}
	var rows []Row
	for n, m := range items {
		if m.Segment != m.Exchange+"_EQ" || (m.Kind != "EQ" && m.Kind != "BE") {
			return nil, fail("UNSUPPORTED_CAPABILITY", "Upstox fixture supports cash equities")
		}
		r, e := normalize("upstox", raw{
			exchange: m.Exchange, kind: m.Kind,
			series: m.Kind, symbol: m.Symbol,
			isin: m.ISIN, token: m.Token,
			tick: string(m.Tick), lot: string(m.Lot),
			tickShift: 2,
		})
		if e != nil {
			return nil, fmt.Errorf("record %d: %w", n+1, e)
		}
		rows = append(rows, r)
	}
	return rows, nil
}
