package report

import (
	"encoding/json"
	"fmt"
	"strings"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Verdicts of a run-to-run comparison.
const (
	VerdictIncrease = "increase"
	VerdictDecrease = "decrease"
	VerdictNoChange = "no_significant_change"
	VerdictUnknown  = "unknown"
)

// ComparisonRow compares one quantile of one metric between two runs.
type ComparisonRow struct {
	PlanID      string          `json:"plan_id"`
	Broker      domain.BrokerID `json:"broker"`
	Metric      string          `json:"metric"`
	Quantile    float64         `json:"quantile"`
	BaselineN   int64           `json:"baseline_n"`
	CandidateN  int64           `json:"candidate_n"`
	BaselineNs  *int64          `json:"baseline_ns"`
	CandidateNs *int64          `json:"candidate_ns"`
	// DeltaNs is candidate minus baseline; nil when either is unknown.
	DeltaNs  *int64   `json:"delta_ns"`
	DeltaPct *float64 `json:"delta_pct"`
	// Verdict is "increase" or "decrease" only when the two confidence
	// intervals do not overlap, and "unknown" when either is missing.
	Verdict string `json:"verdict"`
}

// Comparison is the difference between two stored runs
// (schema run_comparison/v1).
type Comparison struct {
	SchemaVersion  string `json:"schema_version"`
	BaselineRunID  string `json:"baseline_run_id"`
	CandidateRunID string `json:"candidate_run_id"`
	// Differences lists what differs between the two runs besides the
	// measurements; an empty list means they are like for like.
	Differences []string        `json:"differences"`
	Rows        []ComparisonRow `json:"rows"`
}

func sameJSON(a, b any) bool {
	x, _ := json.Marshal(a)
	y, _ := json.Marshal(b)
	return string(x) == string(y)
}

// Compare lines up the brokers and plans two runs have in common.
func Compare(base, cand Summary) (Comparison, error) {
	for _, s := range []Summary{base, cand} {
		if s.SchemaVersion != domain.SchemaReport {
			return Comparison{}, domain.EF(domain.CodeUnsupportedSchema, "schema_version", "got %q, want %q", s.SchemaVersion, domain.SchemaReport)
		}
	}
	c := Comparison{
		SchemaVersion: domain.SchemaComparison, BaselineRunID: base.Metadata.RunID, CandidateRunID: cand.Metadata.RunID,
		Differences: []string{}, Rows: []ComparisonRow{},
	}
	bm, cm := base.Metadata, cand.Metadata
	diff := func(what string, a, b any) {
		if !sameJSON(a, b) {
			c.Differences = append(c.Differences, what)
		}
	}
	diff("mode", bm.Mode, cm.Mode)
	diff("transport", bm.Transport, cm.Transport)
	diff("plans", bm.Plans, cm.Plans)
	diff("instrument", bm.Instrument, cm.Instrument)
	diff("scenario", bm.ScenarioID, cm.ScenarioID)
	diff("tool version", bm.Tool, cm.Tool)
	diff("clock quality", bm.Clock, cm.Clock)

	add := func(plan string, b domain.BrokerID, x, y *domain.PercentileSummary) {
		if x == nil || y == nil {
			return
		}
		for _, q := range []struct{ a, b domain.QuantileEstimate }{{x.P50, y.P50}, {x.P95, y.P95}, {x.P99, y.P99}} {
			row := ComparisonRow{
				PlanID: plan, Broker: b, Metric: x.Metric, Quantile: q.a.Quantile, BaselineN: x.Count, CandidateN: y.Count,
				BaselineNs: q.a.ValueNs, CandidateNs: q.b.ValueNs, Verdict: VerdictUnknown,
			}
			if q.a.ValueNs != nil && q.b.ValueNs != nil {
				d := *q.b.ValueNs - *q.a.ValueNs
				row.DeltaNs = &d
				if *q.a.ValueNs != 0 {
					p := 100 * float64(d) / float64(*q.a.ValueNs)
					row.DeltaPct = &p
				}
			}
			if q.a.CILowNs != nil && q.a.CIHighNs != nil && q.b.CILowNs != nil && q.b.CIHighNs != nil {
				switch {
				case *q.b.CILowNs > *q.a.CIHighNs:
					row.Verdict = VerdictIncrease
				case *q.b.CIHighNs < *q.a.CILowNs:
					row.Verdict = VerdictDecrease
				default:
					row.Verdict = VerdictNoChange
				}
			}
			c.Rows = append(c.Rows, row)
		}
	}
	for _, bp := range base.REST {
		for _, cp := range cand.REST {
			if bp.Plan.ID != cp.Plan.ID {
				continue
			}
			for _, bb := range bp.Brokers {
				for _, cb := range cp.Brokers {
					if bb.Broker != cb.Broker {
						continue
					}
					for _, name := range []string{domain.MetricRTT, domain.MetricTTFB, domain.MetricQuoteAge} {
						add(bp.Plan.ID, bb.Broker, bb.Metric(name), cb.Metric(name))
					}
				}
			}
		}
	}
	for _, bp := range base.Streams {
		for _, cp := range cand.Streams {
			if bp.Plan.ID != cp.Plan.ID {
				continue
			}
			for _, bb := range bp.Brokers {
				for _, cb := range cp.Brokers {
					if bb.Broker != cb.Broker {
						continue
					}
					for _, name := range []string{domain.MetricTickAge, domain.MetricTickGap, domain.MetricWSRecovery} {
						add(bp.Plan.ID, bb.Broker, bb.Metric(name), cb.Metric(name))
					}
				}
			}
		}
	}
	return c, nil
}

// Row returns the comparison of one quantile, or nil.
func (c Comparison) Row(plan string, b domain.BrokerID, metric string, quantile float64) *ComparisonRow {
	for i := range c.Rows {
		r := &c.Rows[i]
		if r.PlanID == plan && r.Broker == b && r.Metric == metric && r.Quantile == quantile {
			return r
		}
	}
	return nil
}

// CompareMarkdown renders a comparison for people.
func CompareMarkdown(c Comparison) string {
	var w strings.Builder
	fmt.Fprintf(&w, "# Run comparison: `%s` (baseline) vs `%s` (candidate)\n\n", c.BaselineRunID, c.CandidateRunID)
	if len(c.Differences) == 0 {
		w.WriteString("The two runs used the same mode, transport, plans, instrument, scenario, tool and clock quality.\n\n")
	} else {
		w.WriteString("The runs differ in: " + strings.Join(c.Differences, ", ") + ". Read the deltas with that in mind.\n\n")
	}
	w.WriteString("A verdict of increase or decrease means the 95% confidence intervals of the two runs do not overlap. `n/a` is unknown, never zero.\n\n")
	var rows [][]string
	for _, r := range c.Rows {
		dp := unknown
		if r.DeltaPct != nil {
			dp = fmt.Sprintf("%+.1f%%", *r.DeltaPct)
		}
		rows = append(rows, []string{r.PlanID, string(r.Broker), r.Metric, fmt.Sprintf("p%.0f", 100*r.Quantile),
			fmt.Sprint(r.BaselineN), fmt.Sprint(r.CandidateN), ns(r.BaselineNs), ns(r.CandidateNs), ns(r.DeltaNs), dp, r.Verdict})
	}
	table(&w, []string{"Plan", "Broker", "Metric", "Quantile", "Baseline n", "Candidate n", "Baseline", "Candidate", "Delta", "Delta %", "Verdict"}, rows)
	return w.String()
}
