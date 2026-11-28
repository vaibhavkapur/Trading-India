package report

import (
	"fmt"
	"math"
	"strings"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

const unknown = "n/a"

// sig3 formats x with three significant figures and no exponent.
func sig3(x float64) string {
	a := math.Abs(x)
	switch {
	case a >= 100:
		return fmt.Sprintf("%.0f", x)
	case a >= 10:
		return fmt.Sprintf("%.1f", x)
	}
	return fmt.Sprintf("%.2f", x)
}

// FormatNs renders nanoseconds with a readable unit.
func FormatNs(v int64) string {
	a := math.Abs(float64(v))
	switch {
	case a >= 1e9:
		return sig3(float64(v)/1e9) + " s"
	case a >= 1e6:
		return sig3(float64(v)/1e6) + " ms"
	case a >= 1e3:
		return sig3(float64(v)/1e3) + " µs"
	}
	return fmt.Sprintf("%d ns", v)
}

func ns(v *int64) string {
	if v == nil {
		return unknown
	}
	return FormatNs(*v)
}

func pct(v *float64) string {
	if v == nil {
		return unknown
	}
	return sig3(100**v) + "%"
}

func proportion(p Proportion) string {
	if p.Rate == nil {
		return unknown
	}
	return fmt.Sprintf("%s (%d/%d; %s to %s)", pct(p.Rate), p.Count, p.Total, pct(p.CILow), pct(p.CIHigh))
}

// quantile renders "value [low, high]" and marks unreliable estimates.
func quantile(q domain.QuantileEstimate) string {
	if q.ValueNs == nil {
		return unknown
	}
	s := FormatNs(*q.ValueNs)
	if q.CILowNs != nil && q.CIHighNs != nil {
		s += fmt.Sprintf(" [%s, %s]", FormatNs(*q.CILowNs), FormatNs(*q.CIHighNs))
	}
	if !q.Reliable {
		s += " †"
	}
	return s
}

func table(w *strings.Builder, header []string, rows [][]string) {
	w.WriteString("| " + strings.Join(header, " | ") + " |\n")
	w.WriteString("|" + strings.Repeat(" --- |", len(header)) + "\n")
	for _, r := range rows {
		w.WriteString("| " + strings.Join(r, " | ") + " |\n")
	}
	w.WriteString("\n")
}

func metricRow(label string, m *domain.PercentileSummary) []string {
	if m == nil {
		return []string{label, "0", unknown, unknown, unknown, unknown, unknown}
	}
	return []string{label, fmt.Sprint(m.Count), quantile(m.P50), quantile(m.P95), quantile(m.P99), ns(m.MinNs), ns(m.MaxNs)}
}

var metricHeader = []string{"n", "p50", "p95", "p99", "min", "max"}

// Markdown renders a summary for people. Everything in it comes from the
// summary, so a stored summary can be rendered again at any time.
func Markdown(s Summary) string {
	var w strings.Builder
	m := s.Metadata
	fmt.Fprintf(&w, "# Broker API benchmark: run `%s`\n\n", m.RunID)

	state := "complete"
	if !m.Complete {
		state = "INCOMPLETE: " + m.IncompleteReason
	}
	table(&w, []string{"Field", "Value"}, [][]string{
		{"Mode / transport", fmt.Sprintf("`%s` / `%s`", m.Mode, m.Transport)},
		{"State", state},
		{"Started (UTC)", m.StartedAt},
		{"Started (Asia/Kolkata)", m.StartedAtIST},
		{"Finished (UTC)", m.FinishedAt},
		{"Inside regular cash session", fmt.Sprint(m.InsideCashSession)},
		{"Instrument", fmt.Sprintf("`%s` (%s %s, synthetic: %t)", m.Instrument.InstrumentID, m.Instrument.Exchange, m.Instrument.Segment, m.Instrument.Synthetic)},
		{"Scenario", orUnknown(m.ScenarioID)},
		{"Seed", fmt.Sprint(m.Seed)},
		{"Config SHA-256", "`" + m.ConfigSHA256 + "`"},
		{"Budget utilization allowed", sig3(m.MaxBudgetUtilization)},
		{"Tool", fmt.Sprintf("%s %s, %s %s/%s, %d CPU", m.Tool.Name, m.Tool.Version, m.Tool.GoVersion, m.Tool.GOOS, m.Tool.GOARCH, m.Tool.NumCPU)},
		{"Monotonic clock", fmt.Sprintf("%s, granularity %s, read overhead %s", m.Clock.MonotonicSource, ns(m.Clock.MonotonicGranularityNs), ns(m.Clock.ReadOverheadNs))},
		{"Wall clock vs source", fmt.Sprintf("%s, offset bound %s, required %s, ages comparable: %t",
			m.Clock.WallSync, ns(m.Clock.WallOffsetBoundNs), FormatNs(m.Clock.RequiredMaxOffsetNs), m.Clock.AgeComparable)},
	})

	var hosts [][]string
	for _, b := range m.Brokers {
		hosts = append(hosts, []string{string(b.Broker), "`" + b.Host + "`", b.CredentialSource, orUnknown(b.SessionID)})
	}
	table(&w, []string{"Broker", "Host", "Credential source", "Session"}, hosts)

	w.WriteString("## Caveats\n\n")
	if len(s.Caveats) == 0 {
		w.WriteString("None.\n\n")
	}
	for _, c := range s.Caveats {
		sc := ""
		if c.Scope != "" {
			sc = " `" + c.Scope + "`"
		}
		fmt.Fprintf(&w, "- **%s**%s: %s\n", c.Code, sc, c.Message)
	}
	if len(s.Caveats) > 0 {
		w.WriteString("\n")
	}
	w.WriteString("`n/a` means the value is unknown or was not measured; it is never zero. " +
		"Intervals in brackets are 95% confidence intervals. † marks an estimate that rests on too few samples.\n\n")

	for _, rp := range s.REST {
		p := rp.Plan
		fmt.Fprintf(&w, "## REST plan `%s`: `%s`\n\n", p.ID, p.Endpoint)
		fmt.Fprintf(&w, "One request every %s for %s after %s of warm-up; connection policy `%s`; timeout %s.\n\n",
			p.Rate.Interval(), p.Window.Duration.D(), p.Window.Warmup.D(), p.Connection, p.Timeout.D())
		w.WriteString("Equivalence:\n\n")
		for _, e := range rp.Equivalence {
			w.WriteString("- " + e + "\n")
		}
		w.WriteString("\n### Coverage and errors\n\n")
		var rows [][]string
		for _, b := range rp.Brokers {
			c := b.Coverage
			rows = append(rows, []string{
				string(b.Broker), fmt.Sprint(c.ScheduledMeasured), fmt.Sprint(c.Measured), fmt.Sprint(c.OK), pct(b.CoverageRatio),
				proportion(b.ErrorRate), fmt.Sprint(b.RateLimited), fmt.Sprint(b.AuthErrors),
				fmt.Sprintf("%d / %d / %d / %d", c.SkippedOverrun, c.SkippedBackoff, c.SkippedHalted, c.SkippedCanceled),
				statusList(b.StatusCounts),
			})
		}
		table(&w, []string{"Broker", "Slots", "Sent", "OK", "Coverage", "Error rate", "429", "Auth", "Skipped (overrun / backoff / halted / canceled)", "Statuses"}, rows)

		for _, sec := range []struct{ title, metric string }{
			{"Round-trip time (successful requests)", domain.MetricRTT},
			{"Time to first byte (successful requests)", domain.MetricTTFB},
		} {
			fmt.Fprintf(&w, "### %s\n\n", sec.title)
			rows = nil
			for _, b := range rp.Brokers {
				rows = append(rows, metricRow(string(b.Broker), b.Metric(sec.metric)))
			}
			table(&w, append([]string{"Broker"}, metricHeader...), rows)
		}

		w.WriteString("### Connection phases (only requests that performed the phase)\n\n")
		rows = nil
		for _, b := range rp.Brokers {
			for _, name := range []string{domain.MetricDNS, domain.MetricConnect, domain.MetricTLS} {
				rows = append(rows, append([]string{string(b.Broker)}, metricRow(name, b.Metric(name))...))
			}
		}
		table(&w, append([]string{"Broker", "Phase"}, metricHeader...), rows)

		w.WriteString("### Quote age (receive time minus source timestamp; not a latency)\n\n")
		rows = nil
		for _, b := range rp.Brokers {
			st := b.SourceTs
			kind, counts := "not provided by this endpoint", unknown
			if st.Kind != domain.SourceTsNone {
				kind = fmt.Sprintf("%s (`%s`, resolution %s)", st.Kind, st.Field, FormatNs(st.ResolutionNs))
				counts = fmt.Sprintf("%d / %d / %d", st.Present, st.Missing, st.Invalid)
			}
			r := metricRow(string(b.Broker), b.Metric(domain.MetricQuoteAge))
			rows = append(rows, append([]string{r[0], kind, counts}, r[1:]...))
		}
		table(&w, append([]string{"Broker", "Source timestamp", "Present / missing / invalid"}, metricHeader...), rows)

		w.WriteString("### Schedule lag (request start minus slot time)\n\n")
		rows = nil
		for _, b := range rp.Brokers {
			rows = append(rows, metricRow(string(b.Broker), b.Metric(domain.MetricScheduleLag)))
		}
		table(&w, append([]string{"Broker"}, metricHeader...), rows)

		if len(rp.Comparisons) > 0 {
			w.WriteString("### Paired comparisons (A minus B over shared slots)\n\n")
			rows = nil
			for _, c := range rp.Comparisons {
				ci := unknown
				if c.CILowNs != nil && c.CIHighNs != nil {
					ci = fmt.Sprintf("[%s, %s]", FormatNs(*c.CILowNs), FormatNs(*c.CIHighNs))
				}
				rows = append(rows, []string{c.Metric, string(c.A), string(c.B), fmt.Sprint(c.Pairs), ns(c.MedianDiffNs), ci,
					fmt.Sprintf("%d / %d / %d", c.ALower, c.BLower, c.Ties), conclusion(c)})
			}
			table(&w, []string{"Metric", "A", "B", "Pairs", "Median difference", "95% CI", "A lower / B lower / ties", "Conclusion"}, rows)
		}
		if len(rp.NotCompared) > 0 {
			w.WriteString("Not compared:\n\n")
			for _, n := range rp.NotCompared {
				fmt.Fprintf(&w, "- %s, %s vs %s: %s.\n", n.Metric, n.A, n.B, n.Reason)
			}
			w.WriteString("\n")
		}
	}

	for _, sp := range s.Streams {
		p := sp.Plan
		fmt.Fprintf(&w, "## Stream plan `%s`: `%s`\n\n", p.ID, p.Endpoint)
		fmt.Fprintf(&w, "Window %s after %s of warm-up; a silent stream is declared stale after %s; reconnect backoff %s to %s.\n\n",
			p.Window.Duration.D(), p.Window.Warmup.D(), p.Stream.StaleAfter.D(), p.Stream.BackoffInitial.D(), p.Stream.BackoffMax.D())
		var rows [][]string
		for _, b := range sp.Brokers {
			missed := unknown
			if b.MissedTicks != nil {
				missed = fmt.Sprint(*b.MissedTicks)
			}
			rows = append(rows, []string{string(b.Broker), fmt.Sprint(b.Ticks), fmt.Sprint(b.TicksNoSourceTs), missed,
				fmt.Sprint(b.ConnectAttempts), statusList(b.ConnectStatusCounts), fmt.Sprint(len(b.Outages)), fmt.Sprint(b.UnrecoveredOutages)})
		}
		table(&w, []string{"Broker", "Ticks", "Without source timestamp", "Missed", "Connect attempts", "Connect statuses", "Outages", "Unrecovered"}, rows)

		rows = nil
		for _, b := range sp.Brokers {
			for _, name := range []string{domain.MetricTickAge, domain.MetricTickGap, domain.MetricWSConnect, domain.MetricWSRecovery, domain.MetricWSBlackout} {
				rows = append(rows, append([]string{string(b.Broker)}, metricRow(name, b.Metric(name))...))
			}
		}
		table(&w, append([]string{"Broker", "Metric"}, metricHeader...), rows)

		rows = nil
		for _, b := range sp.Brokers {
			for i, o := range b.Outages {
				rows = append(rows, []string{string(b.Broker), fmt.Sprint(i + 1), o.Cause, FormatNs(o.DetectedNs), fmt.Sprint(o.Attempts), ns(o.RecoveryNs), ns(o.BlackoutNs)})
			}
		}
		if len(rows) > 0 {
			w.WriteString("Outages (times are offsets from the run start):\n\n")
			table(&w, []string{"Broker", "#", "Cause", "Detected at", "Reconnect attempts", "Recovery", "Blackout"}, rows)
		}
	}

	w.WriteString("## Rate budgets\n\n")
	var rows [][]string
	for _, u := range s.RateUsage {
		for _, b := range u.Budgets {
			within := "yes"
			if !b.Within {
				within = "NO"
			}
			verified := "verified"
			if !u.BudgetVerified {
				verified = "unverified"
			}
			rows = append(rows, []string{string(u.Broker), u.Group, fmt.Sprint(u.Requests),
				fmt.Sprintf("%d per %s (%s)", b.MaxRequests, b.Window.D(), verified), fmt.Sprintf("%d per %s", b.MaxRequests, b.EnforcedWindow.D()),
				fmt.Sprint(b.PeakInWindow), fmt.Sprint(b.PeakInEnforcedWindow), within})
		}
	}
	table(&w, []string{"Broker", "Group", "Requests", "Documented budget", "Enforced by client", "Peak in documented window", "Peak in enforced window", "Within budget"}, rows)

	w.WriteString("## Assumptions\n\n")
	for _, a := range s.Assumptions {
		line := fmt.Sprintf("- `%s`: %s", a.ID, a.Text)
		if a.Verification != "" {
			line += " [" + a.Verification
			if a.CheckedOn != "" {
				line += " " + a.CheckedOn
			}
			line += "]"
		}
		if a.SourceURL != "" {
			line += " <" + a.SourceURL + ">"
		}
		w.WriteString(line + "\n")
	}
	return w.String()
}

func orUnknown(s string) string {
	if s == "" {
		return unknown
	}
	return s
}

func statusList(m map[domain.Status]int64) string {
	var parts []string
	for _, st := range domain.AllStatuses() {
		if n := m[st]; n > 0 {
			parts = append(parts, fmt.Sprintf("%s %d", st, n))
		}
	}
	if len(parts) == 0 {
		return "none"
	}
	return strings.Join(parts, ", ")
}

func conclusion(c PairedComparison) string {
	switch c.Conclusion {
	case ConclusionALower:
		return string(c.A) + " lower"
	case ConclusionBLower:
		return string(c.B) + " lower"
	case ConclusionInconclusive:
		return "no difference shown"
	case ConclusionTooFewPairs:
		return "too few pairs"
	}
	return "no shared slots"
}
