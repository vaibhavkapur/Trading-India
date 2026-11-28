package monitor

import (
	"bufio"
	"context"
	"crypto/sha256"
	"fmt"
	"io"
	"sort"
	"time"
)

type Diagnostic struct {
	Line    int    `json:"line"`
	QuoteID string `json:"quote_id"`
	Code    Code   `json:"code"`
}
type VenueStats struct {
	Rows     int    `json:"rows"`
	Accepted int    `json:"accepted_quotes"`
	MaxAgeMS *int64 `json:"max_observed_age_ms"`
}
type Stats struct {
	Rows          int                    `json:"input_rows"`
	Joins         int                    `json:"aligned_pairs"`
	PositiveGross int                    `json:"positive_gross_directions"`
	PositiveNet   int                    `json:"positive_net_directions"`
	CostReversals int                    `json:"positive_gross_negative_net"`
	Codes         map[Code]int           `json:"diagnostics_by_code"`
	Venues        map[string]*VenueStats `json:"venue_coverage"`
}
type Distribution struct {
	Samples int   `json:"samples"`
	Min     int64 `json:"min"`
	Median  int64 `json:"lower_median"`
	Max     int64 `json:"max"`
}

func distribution(samples []int64) *Distribution {
	if len(samples) == 0 {
		return nil
	}
	sort.Slice(samples, func(i, j int) bool { return samples[i] < samples[j] })
	return &Distribution{len(samples), samples[0], samples[(len(samples)-1)/2], samples[len(samples)-1]}
}

type Report struct {
	Version     string        `json:"schema_version"`
	ID          string        `json:"job_id"`
	Status      string        `json:"status"`
	Config      Config        `json:"assumptions"`
	Stats       Stats         `json:"statistics"`
	Events      []Discrepancy `json:"events"`
	Diagnostics []Diagnostic  `json:"diagnostics"`
	Unmatched   []MatchKey    `json:"unmatched_pairs,omitempty"`
	Liquidity   *Distribution `json:"matched_size_shares"`
	Durations   *Distribution `json:"observed_positive_spans_ms"`
}
type side struct {
	listing   Listing
	quote     *Quote
	watermark time.Time
}
type span struct{ start, last, expires time.Time }
type pairState struct {
	pair     Pair
	nse, bse side
	aligned  bool
	spans    [2]span
}

func (s *span) finish(samples *[]int64) {
	if !s.start.IsZero() {
		*samples = append(*samples, s.last.Sub(s.start).Milliseconds())
		*s = span{}
	}
}
func (s *span) observe(d Discrepancy, expires time.Time, samples *[]int64) {
	if d.Net <= 0 || d.Observed.After(s.expires) {
		s.finish(samples)
	}
	if d.Net <= 0 {
		return
	}
	if s.start.IsZero() {
		s.start = d.Observed
	}
	s.last = d.Observed
	s.expires = expires
}
func (r *Report) diagnostic(q Quote, code Code) {
	r.Stats.Codes[code]++
	r.Diagnostics = append(r.Diagnostics, Diagnostic{r.Stats.Rows, q.ID, code})
}
func (ps *pairState) observe(c Config, policyID string, q Quote, r *Report, sizes, durations *[]int64) {
	v := r.Stats.Venues[q.Venue]
	current := &ps.nse
	if q.Venue == "BSE" {
		current = &ps.bse
	}
	if !q.Exchange.IsZero() && q.Exchange.Before(current.watermark) {
		r.diagnostic(q, "out_of_order")
		return
	}
	if !q.Exchange.IsZero() && !q.Exchange.After(q.Ingest) {
		current.watermark = q.Exchange
		age := q.Ingest.Sub(q.Exchange).Milliseconds()
		if v.MaxAgeMS == nil || age > *v.MaxAgeMS {
			v.MaxAgeMS = &age
		}
	}
	if code := q.check(current.listing, c); code != "" {
		current.quote = nil
		r.diagnostic(q, code)
		for j := range ps.spans {
			ps.spans[j].finish(durations)
		}
		return
	}
	current.quote = &q
	v.Accepted++
	n, b := ps.nse.quote, ps.bse.quote
	if n == nil || b == nil {
		r.diagnostic(q, "awaiting_counterpart")
		return
	}
	age := max(q.Ingest.Sub(n.Exchange), q.Ingest.Sub(b.Exchange))
	skew := n.Exchange.Sub(b.Exchange).Abs()
	var reason Code
	if age > time.Duration(*c.AgeMS)*time.Millisecond {
		reason = Stale
	} else if skew > time.Duration(*c.SkewMS)*time.Millisecond {
		reason = "unaligned_quotes"
	}
	if reason != "" {
		r.diagnostic(q, reason)
		for j := range ps.spans {
			ps.spans[j].finish(durations)
		}
		return
	}
	ps.aligned = true
	r.Stats.Joins++
	directions := [2]Discrepancy{
		calculate(c, policyID, ps.pair, *n, *b, ps.bse.listing, age, skew),
		calculate(c, policyID, ps.pair, *b, *n, ps.nse.listing, age, skew),
	}
	expires := q.Ingest.Add(time.Duration(*c.AgeMS)*time.Millisecond - age)
	for j, d := range directions {
		r.Events = append(r.Events, d)
		*sizes = append(*sizes, d.Quantity)
		if d.Gross > 0 {
			r.Stats.PositiveGross++
			if d.Net < 0 {
				r.Stats.CostReversals++
			}
		}
		if d.Net > 0 {
			r.Stats.PositiveNet++
		}
		ps.spans[j].observe(d, expires, durations)
	}
}

func Replay(ctx context.Context, c Config, feed io.Reader) (*Report, error) {
	if err := c.Validate(); err != nil {
		return nil, err
	}
	r := &Report{Version: "monitor.report/v1", Status: "complete", Config: c, Stats: Stats{Codes: map[Code]int{}, Venues: map[string]*VenueStats{"NSE": {}, "BSE": {}}}, Events: []Discrepancy{}, Diagnostics: []Diagnostic{}}
	pairs := make([]pairState, len(c.Pairs))
	lookup := map[string]*pairState{}
	for i, p := range c.Pairs {
		ps := &pairs[i]
		ps.pair = p
		ps.nse.listing = p.NSE
		ps.bse.listing = p.BSE
		for _, l := range []Listing{p.NSE, p.BSE} {
			lookup[l.Venue+"/"+l.ID] = ps
		}
	}
	seen := map[string]bool{}
	var lastIngest time.Time
	policyID := digest(c)
	h := sha256.New()
	scanner := bufio.NewScanner(io.TeeReader(feed, h))
	var sizes, durations []int64
	for scanner.Scan() {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		r.Stats.Rows++
		line := r.Stats.Rows
		if line > maxRows {
			return nil, fmt.Errorf("row limit: %w", Invalid)
		}
		var q Quote
		if err := Decode(scanner.Bytes(), &q); err != nil {
			return nil, fmt.Errorf("line %d: %w", line, err)
		}
		if err := q.envelope(c); err != nil {
			return nil, fmt.Errorf("line %d: %w", line, err)
		}
		q.Exchange = q.Exchange.UTC()
		q.Receive = q.Receive.UTC()
		q.Ingest = q.Ingest.UTC()
		if q.Ingest.Before(lastIngest) || seen[q.ID] {
			return nil, fmt.Errorf("line %d: %w", line, Invalid)
		}
		seen[q.ID] = true
		lastIngest = q.Ingest
		r.Stats.Venues[q.Venue].Rows++
		ps := lookup[q.Venue+"/"+q.Listing]
		if ps == nil {
			r.diagnostic(q, "unknown_listing")
			continue
		}
		ps.observe(c, policyID, q, r, &sizes, &durations)
	}
	if scanner.Err() == bufio.ErrTooLong {
		return nil, fmt.Errorf("line %d exceeds size limit: %w", r.Stats.Rows+1, Invalid)
	}
	if scanner.Err() != nil {
		return nil, fmt.Errorf("feed read after line %d: %w", r.Stats.Rows, Unavailable)
	}
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	if r.Stats.Rows == 0 {
		return nil, Unavailable
	}
	for i := range pairs {
		if !pairs[i].aligned {
			r.Status = "partial"
			r.Unmatched = append(r.Unmatched, pairs[i].pair.Key())
		}
		for j := range pairs[i].spans {
			pairs[i].spans[j].finish(&durations)
		}
	}
	r.Liquidity = distribution(sizes)
	r.Durations = distribution(durations)
	r.ID = digest([]string{policyID, fmt.Sprintf("%x", h.Sum(nil))})
	if r.Stats.Joins == 0 || len(r.Diagnostics) > r.Stats.Codes["awaiting_counterpart"] {
		r.Status = "partial"
	}
	return r, nil
}
