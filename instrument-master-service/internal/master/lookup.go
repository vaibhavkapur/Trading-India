package master

import (
	"slices"
	"sort"
	"time"
)

type Query struct{ AsOf, Symbol, ID, Exchange, Segment, Series, Broker, Token string }
type Mapping struct {
	Broker    string  `json:"broker"`
	Token     string  `json:"token"`
	ID        string  `json:"instrument_id"`
	ValidFrom string  `json:"valid_from"`
	ValidTo   *string `json:"valid_to"`
	Source    Source  `json:"source"`
}
type Result struct {
	Schema     int          `json:"schema_version"`
	Mode       string       `json:"mode"`
	AsOf       string       `json:"as_of"`
	Effective  string       `json:"effective_date"`
	Ingested   time.Time    `json:"ingested_at"`
	Revision   string       `json:"revision"`
	Candidates []Instrument `json:"candidates"`
	Mappings   []Mapping    `json:"mappings,omitempty"`
}

func (q Query) validate() error {
	if !ValidDate(q.AsOf) {
		return invalid("as_of must be YYYY-MM-DD")
	}
	n := 0
	for _, s := range []string{q.Symbol, q.ID, q.Token} {
		if s != "" {
			n++
		}
	}
	if n != 1 {
		return invalid("supply exactly one of symbol, id or token")
	}
	if q.Symbol != "" && !nameRE.MatchString(q.Symbol) {
		return invalid("invalid symbol")
	}
	if q.ID != "" && !validID(q.ID) {
		return invalid("invalid instrument id")
	}
	if q.Token != "" && (q.Broker == "" || !tokenRE.MatchString(q.Token)) {
		return invalid("token requires broker and valid syntax")
	}
	if q.Broker != "" && !slices.Contains(Brokers, q.Broker) {
		return fail("UNSUPPORTED_CAPABILITY", "unsupported broker")
	}
	if q.Exchange != "" && !slices.Contains([]string{"NSE", "BSE"}, q.Exchange) {
		return fail("UNSUPPORTED_CAPABILITY", "unsupported exchange")
	}
	if q.Segment != "" && !slices.Contains([]string{"CASH", "FUT", "OPT"}, q.Segment) {
		return fail("UNSUPPORTED_CAPABILITY", "unsupported segment")
	}
	if q.Segment != "" && q.Broker != "" {
		for _, cap := range Capabilities() {
			if cap.Broker == q.Broker && !slices.Contains(cap.Segments, q.Segment) {
				return fail("UNSUPPORTED_CAPABILITY", "segment unavailable for broker fixture")
			}
		}
	}
	if q.Series != "" && !nameRE.MatchString(q.Series) {
		return invalid("invalid series")
	}
	return nil
}
func Lookup(history []Snapshot, q Query) (Result, error) {
	result := Result{Schema: Version, Mode: "fixture", AsOf: q.AsOf, Candidates: []Instrument{}}
	if e := q.validate(); e != nil {
		return result, e
	}
	if len(history) == 0 {
		return result, fail("SOURCE_UNAVAILABLE", "registry has no accepted snapshot")
	}
	p := sort.Search(len(history), func(n int) bool { return history[n].Effective > q.AsOf }) - 1
	if p < 0 {
		return result, fail("NOT_FOUND", "before first effective snapshot")
	}
	s := history[p]
	result.Revision = s.Revision
	result.Effective = s.Effective
	result.Ingested = s.Ingested
	seen := map[string]bool{}
	for _, r := range s.Rows {
		i := r.Instrument
		if (i.Expiry != "" && q.AsOf > i.Expiry) ||
			(q.Symbol != "" && q.Symbol != i.Symbol) ||
			(q.ID != "" && q.ID != i.ID) ||
			(q.Token != "" && q.Token != r.Token) ||
			(q.Broker != "" && q.Broker != r.Broker) ||
			(q.Exchange != "" && q.Exchange != i.Exchange) ||
			(q.Segment != "" && q.Segment != i.Segment) ||
			(q.Series != "" && q.Series != i.Series) {
			continue
		}
		if !seen[i.ID] {
			seen[i.ID] = true
			result.Candidates = append(result.Candidates, i)
		}
		result.Mappings = append(result.Mappings, mapping(history, p, r))
	}
	sort.Slice(result.Candidates, func(i, j int) bool { return result.Candidates[i].ID < result.Candidates[j].ID })
	switch len(result.Candidates) {
	case 0:
		return result, fail("NOT_FOUND", "no active listing matches")
	case 1:
		return result, nil
	default:
		return result, fail("AMBIGUOUS_LOOKUP", "qualify the lookup with a venue, series or canonical id")
	}
}
func mapping(h []Snapshot, p int, r Row) Mapping {
	contains := func(s Snapshot) bool {
		// Rows are sorted by broker/token at ingestion.
		n := sort.Search(len(s.Rows), func(n int) bool {
			x := s.Rows[n]
			return x.Broker > r.Broker || (x.Broker == r.Broker && x.Token >= r.Token)
		})
		if n == len(s.Rows) {
			return false
		}
		v := s.Rows[n]
		return v.Broker == r.Broker && v.Token == r.Token && v.Instrument.ID == r.Instrument.ID
	}
	first, last := p, p+1
	for first > 0 && contains(h[first-1]) {
		first--
	}
	for last < len(h) && contains(h[last]) {
		last++
	}
	var end *string
	if last < len(h) {
		end = &h[last].Effective
	}
	if r.Instrument.Expiry != "" {
		t, _ := time.Parse(time.DateOnly, r.Instrument.Expiry)
		after := t.AddDate(0, 0, 1).Format(time.DateOnly)
		if end == nil || after < *end {
			end = &after
		}
	}
	m := Mapping{Broker: r.Broker, Token: r.Token, ID: r.Instrument.ID, ValidFrom: h[first].Effective, ValidTo: end}
	for _, source := range h[p].Sources {
		if source.Broker == r.Broker {
			m.Source = source
			break
		}
	}
	return m
}

type Capability struct {
	Broker       string   `json:"broker"`
	Format       string   `json:"format"`
	Segments     []string `json:"segments"`
	LiveVerified bool     `json:"live_verified"`
}

func Capabilities() []Capability {
	return []Capability{
		{"dhan", "csv", []string{"CASH"}, false},
		{"groww", "csv", []string{"CASH", "FUT", "OPT"}, false},
		{"upstox", "json", []string{"CASH"}, false},
		{"zerodha", "csv", []string{"CASH", "FUT", "OPT"}, false},
	}
}
