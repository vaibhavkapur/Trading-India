package report_test

import (
	"encoding/json"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/engine"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/ratelimit"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/report"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/testkit"
)

const ms = int64(time.Millisecond)

func endpoint(t *testing.T, b domain.BrokerID, op domain.Operation) brokers.Endpoint {
	t.Helper()
	a, _ := brokers.Get(b)
	e, err := a.Profile().Endpoint(op)
	if err != nil {
		t.Fatal(err)
	}
	return e
}

type obs struct {
	slot    int
	status  domain.Status
	rttMs   int64
	ageMs   *int64 // nil: no source timestamp
	invalid bool
	warmup  bool
}

func age(v int64) *int64 { return &v }

// result builds a raw REST result from a list of observations.
func result(t *testing.T, b domain.BrokerID, plan domain.ProbePlan, scheduled int64, in []obs) engine.RESTResult {
	t.Helper()
	ep := endpoint(t, b, plan.Endpoint)
	r := engine.RESTResult{Broker: b, Plan: plan, Endpoint: ep}
	r.Coverage.Scheduled, r.Coverage.ScheduledMeasured = scheduled, scheduled
	for _, o := range in {
		start := int64(o.slot) * 2000 * ms
		s := domain.Sample{
			SchemaVersion: domain.SchemaSample, RunID: "r", PlanID: plan.ID, Broker: b, Operation: plan.Endpoint, Slot: o.slot,
			Warmup: o.warmup, IntendedNs: start, StartNs: start, EndNs: start + o.rttMs*ms,
			ObservedAtUnixNs: testkit.Epoch.UnixNano() + start + o.rttMs*ms, SourceTsKind: domain.SourceTsNone,
			SourceTsInvalid: o.invalid, Status: o.status,
		}
		if o.ageMs != nil {
			src := s.ObservedAtUnixNs - *o.ageMs*ms
			s.SourceTsUnixNs, s.SourceTsKind = &src, ep.SourceTs
		}
		if err := s.Validate(); err != nil {
			t.Fatal(err)
		}
		r.Samples = append(r.Samples, s)
		r.Coverage.Sent++
		if !o.warmup {
			r.Coverage.Measured++
			if o.status == domain.StatusOK {
				r.Coverage.OK++
			}
		}
	}
	return r
}

func meta(plans ...domain.ProbePlan) domain.RunMetadata {
	zero := int64(0)
	return domain.RunMetadata{
		SchemaVersion: domain.SchemaRunMetadata, RunID: "r", Mode: domain.ModeFixture, Transport: "simulated", Complete: true,
		Clock: domain.ClockQuality{MonotonicSource: "virtual", WallSync: domain.WallSyncSameClock, WallOffsetBoundNs: &zero, AgeComparable: true},
		Plans: plans, Instrument: testkit.Instrument(), MaxBudgetUtilization: 0.5,
	}
}

func TestBuildKeepsUnknownsUnknownAndClassesApart(t *testing.T) {
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 0, 20*time.Second)
	z := result(t, domain.Zerodha, plan, 10, []obs{
		{slot: 0, status: domain.StatusOK, rttMs: 999, ageMs: age(5000), warmup: true}, // excluded everywhere
		{slot: 1, status: domain.StatusOK, rttMs: 40, ageMs: age(1200)},
		{slot: 2, status: domain.StatusOK, rttMs: 50},                // no timestamp
		{slot: 3, status: domain.StatusOK, rttMs: 60, invalid: true}, // unusable timestamp
		{slot: 4, status: domain.StatusRateLimited, rttMs: 5},
		{slot: 5, status: domain.StatusRateLimited, rttMs: 5},
		{slot: 6, status: domain.StatusAuthError, rttMs: 5},
		{slot: 7, status: domain.StatusOK, rttMs: 70, ageMs: age(-3)}, // local clock behind the source
	})
	z.Coverage.SkippedBackoff = 2
	d := result(t, domain.Dhan, plan, 10, []obs{
		{slot: 1, status: domain.StatusOK, rttMs: 30, ageMs: age(900)},
		{slot: 2, status: domain.StatusOK, rttMs: 30, ageMs: age(900)},
		{slot: 4, status: domain.StatusOK, rttMs: 30, ageMs: age(900)},
		{slot: 7, status: domain.StatusOK, rttMs: 90, ageMs: age(900)},
	})
	s := report.Build(meta(plan), &engine.Result{RunID: "r", Epoch: testkit.Epoch, REST: []engine.RESTResult{d, z}})

	if len(s.REST) != 1 || len(s.REST[0].Brokers) != 2 {
		t.Fatalf("report shape: %+v", s.REST)
	}
	zb := s.REST[0].Brokers[1]
	if zb.Broker != domain.Zerodha {
		t.Fatal("brokers out of order")
	}
	// Rate limiting and authentication failures are separate counts.
	if zb.RateLimited != 2 || zb.AuthErrors != 1 || zb.StatusCounts[domain.StatusOK] != 4 {
		t.Fatalf("status counts %v, 429=%d auth=%d", zb.StatusCounts, zb.RateLimited, zb.AuthErrors)
	}
	if zb.ErrorRate.Count != 3 || zb.ErrorRate.Total != 7 || zb.ErrorRate.Rate == nil || zb.ErrorRate.CILow == nil {
		t.Fatalf("error rate %+v", zb.ErrorRate)
	}
	if *zb.CoverageRatio != 0.4 {
		t.Fatalf("coverage %v, want 4 ok of 10 scheduled", *zb.CoverageRatio)
	}
	// rtt covers the four successful, measured requests only.
	rtt := zb.Metric(domain.MetricRTT)
	if rtt.Count != 4 || *rtt.MinNs != 40*ms || *rtt.MaxNs != 70*ms {
		t.Fatalf("rtt %+v", rtt)
	}
	// Two responses lacked a usable timestamp: counted, never aged. The
	// negative age is reported as excluded, not clamped to zero.
	st, qa := zb.SourceTs, zb.Metric(domain.MetricQuoteAge)
	if st.Present != 2 || st.Missing != 1 || st.Invalid != 1 {
		t.Fatalf("source timestamps %+v", st)
	}
	if qa.Count != 1 || qa.ExcludedNegative != 1 || *qa.MinNs != 1200*ms || *qa.MaxNs != 1200*ms {
		t.Fatalf("quote age %+v", qa)
	}
	// Phases nobody measured are unknown.
	for _, name := range []string{domain.MetricDNS, domain.MetricConnect, domain.MetricTLS, domain.MetricTTFB} {
		m := zb.Metric(name)
		if m.Count != 0 || m.P50.ValueNs != nil || m.MinNs != nil || m.MeanNs != nil {
			t.Fatalf("%s must be unknown: %+v", name, m)
		}
	}
	// Small samples are flagged.
	if rtt.P50.Reliable || rtt.P99.Reliable || rtt.P99.Caveat == "" {
		t.Fatalf("4 samples cannot give reliable quantiles: %+v", rtt)
	}

	// Pairs are the slots in which both brokers succeeded: 1, 2 and 7.
	var cmp *report.PairedComparison
	for i := range s.REST[0].Comparisons {
		if s.REST[0].Comparisons[i].Metric == domain.MetricRTT {
			cmp = &s.REST[0].Comparisons[i]
		}
	}
	if cmp == nil || cmp.A != domain.Dhan || cmp.B != domain.Zerodha || cmp.Pairs != 3 || *cmp.MedianDiffNs != -10*ms {
		t.Fatalf("paired comparison %+v", cmp)
	}
	if cmp.Conclusion != report.ConclusionTooFewPairs {
		t.Fatalf("3 pairs cannot be conclusive, got %s", cmp.Conclusion)
	}
	// Dhan stamps the last trade, Zerodha the quote: ages are not compared.
	if len(s.REST[0].NotCompared) != 1 || !strings.Contains(s.REST[0].NotCompared[0].Reason, "kind") {
		t.Fatalf("not compared: %+v", s.REST[0].NotCompared)
	}

	codes := map[string]int{}
	for _, c := range s.Caveats {
		codes[c.Code]++
	}
	for _, want := range []string{report.CaveatFixtureData, report.CaveatSimulatedTime, report.CaveatUnverifiedEndpoint,
		report.CaveatLowCoverage, report.CaveatSourceTsMissing, report.CaveatUnreliableQuantile} {
		if codes[want] == 0 {
			t.Errorf("missing caveat %s in %v", want, codes)
		}
	}

	md := report.Markdown(s)
	for _, want := range []string{"n/a", "†", "rate_limited 2", "auth_error 1", "2 / 1 / 1", "too few pairs", "Fixture run"} {
		if !strings.Contains(md, want) {
			t.Errorf("markdown lacks %q", want)
		}
	}
	// The JSON form keeps unknown values null.
	raw, _ := json.Marshal(zb.Metric(domain.MetricDNS))
	if !strings.Contains(string(raw), `"value_ns":null`) || !strings.Contains(string(raw), `"min_ns":null`) {
		t.Errorf("unknown metric not null in JSON: %s", raw)
	}
}

func TestPairedConclusionNeedsEvidence(t *testing.T) {
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 0, 80*time.Second)
	var a, b, c []obs
	for k := range 40 {
		a = append(a, obs{slot: k, status: domain.StatusOK, rttMs: 30 + int64(k%3)})
		b = append(b, obs{slot: k, status: domain.StatusOK, rttMs: 50 + int64(k%5)})
		c = append(c, obs{slot: k, status: domain.StatusOK, rttMs: 31 + int64((k*7)%3) - int64(k%2)})
	}
	res := &engine.Result{REST: []engine.RESTResult{
		result(t, domain.Groww, plan, 40, a), result(t, domain.Upstox, plan, 40, b), result(t, domain.Zerodha, plan, 40, c),
	}}
	s := report.Build(meta(plan), res)
	got := map[string]string{}
	for _, cmp := range s.REST[0].Comparisons {
		if cmp.Metric == domain.MetricRTT {
			got[string(cmp.A)+"-"+string(cmp.B)] = cmp.Conclusion
		}
	}
	if got["groww-upstox"] != report.ConclusionALower || got["upstox-zerodha"] != report.ConclusionBLower {
		t.Fatalf("clear differences not found: %v", got)
	}
	if got["groww-zerodha"] != report.ConclusionInconclusive {
		t.Fatalf("a difference within noise must be inconclusive: %v", got)
	}
}

func TestStreamReportLeavesUnrecoveredOutageUnknown(t *testing.T) {
	plan := testkit.StreamPlan("ticks", 0, 60*time.Second, 3*time.Second)
	seq := func(v int64) *int64 { return &v }
	src := func(recvMs int64) *int64 { v := testkit.Epoch.UnixNano() + (recvMs-20)*ms; return &v }
	tick := func(recvMs, n int64, withTs bool) engine.TickObs {
		o := engine.TickObs{RecvNs: recvMs * ms, ObservedAtUnixNs: testkit.Epoch.UnixNano() + recvMs*ms, Seq: seq(n)}
		if withTs {
			o.SourceTsUnixNs = src(recvMs)
		}
		return o
	}
	last, rec := 1000*ms, 4000*ms
	sr := engine.StreamResult{
		Broker: domain.Groww, Plan: plan,
		Attempts: []engine.ConnectAttempt{{StartNs: 0, EndNs: 15 * ms, Status: domain.StatusOK}, {StartNs: 3000 * ms, EndNs: 3015 * ms, Status: domain.StatusOK}},
		Ticks:    []engine.TickObs{tick(500, 0, true), tick(1000, 1, false), tick(4000, 7, true)},
		Outages: []engine.Outage{
			{DetectedNs: 2000 * ms, Cause: engine.CauseClosed, LastTickNs: &last, Attempts: 1, RecoveredNs: &rec},
			{DetectedNs: 50000 * ms, Cause: engine.CauseStalled, LastTickNs: &rec, Attempts: 5},
		},
	}
	s := report.Build(meta(plan), &engine.Result{Streams: []engine.StreamResult{sr}})
	b := s.Streams[0].Brokers[0]
	if b.Ticks != 3 || b.TicksWithSourceTs != 2 || b.TicksNoSourceTs != 1 || *b.MissedTicks != 5 {
		t.Fatalf("ticks %+v", b)
	}
	if m := b.Metric(domain.MetricTickAge); m.Count != 2 || *m.MaxNs != 20*ms {
		t.Fatalf("tick age must cover only ticks with a timestamp: %+v", m)
	}
	if b.UnrecoveredOutages != 1 || len(b.Outages) != 2 {
		t.Fatalf("outages %+v", b.Outages)
	}
	if o := b.Outages[0]; *o.RecoveryNs != 2000*ms || *o.BlackoutNs != 3000*ms {
		t.Fatalf("recovered outage %+v", o)
	}
	if o := b.Outages[1]; o.RecoveryNs != nil || o.BlackoutNs != nil || o.RecoveredNs != nil {
		t.Fatalf("an unrecovered outage has no recovery time: %+v", o)
	}
	if m := b.Metric(domain.MetricWSRecovery); m.Count != 1 {
		t.Fatalf("ws_recovery %+v", m)
	}
}

func TestRateUsageFlagsABudgetThatWasExceeded(t *testing.T) {
	g := engine.GroupUsage{
		Broker: domain.Zerodha, Group: "quote", Grants: 9,
		Documented: []ratelimit.BudgetStats{{Budget: ratelimit.Budget{Max: 1, Window: time.Second}, MaxObserved: 2}},
		Enforced:   []ratelimit.BudgetStats{{Budget: ratelimit.Budget{Max: 1, Window: 2 * time.Second}, MaxObserved: 3}},
	}
	s := report.Build(meta(), &engine.Result{Groups: []engine.GroupUsage{g}})
	u := s.RateUsage[0]
	if u.Budgets[0].Within || !u.BudgetVerified || u.Budgets[0].EnforcedWindow.D() != 2*time.Second {
		t.Fatalf("usage %+v", u)
	}
	found := false
	for _, c := range s.Caveats {
		found = found || c.Code == report.CaveatBudgetExceeded
	}
	if !found || !strings.Contains(report.Markdown(s), "| NO |") {
		t.Fatal("an exceeded budget must be flagged in the caveats and the table")
	}
}

func TestFormatNs(t *testing.T) {
	for in, want := range map[int64]string{
		0: "0 ns", 999: "999 ns", 1500: "1.50 µs", 12_340_000: "12.3 ms", 123_400_000: "123 ms", 999_600_000: "1000 ms",
		1_000_000_000: "1.00 s", -2_500_000: "-2.50 ms", 61_000_000_000: "61.0 s",
	} {
		if got := report.FormatNs(in); got != want {
			t.Errorf("FormatNs(%d) = %q, want %q", in, got, want)
		}
	}
}

func TestCompare(t *testing.T) {
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 0, 80*time.Second)
	mk := func(id string, shift int64, n int) report.Summary {
		var o []obs
		for k := range n {
			o = append(o, obs{slot: k, status: domain.StatusOK, rttMs: 40 + int64(k%4) + shift})
		}
		m := meta(plan)
		m.RunID = id
		return report.Build(m, &engine.Result{REST: []engine.RESTResult{result(t, domain.Groww, plan, int64(n), o)}})
	}
	base := mk("base", 0, 40)
	c, err := report.Compare(base, mk("slow", 100, 40))
	if err != nil {
		t.Fatal(err)
	}
	row := c.Row("full", domain.Groww, domain.MetricRTT, 0.5)
	if row == nil || row.Verdict != report.VerdictIncrease || row.BaselineN != 40 || len(c.Differences) != 0 {
		t.Fatalf("row %+v, differences %v", row, c.Differences)
	}
	// Quantiles come from a histogram with three significant figures.
	if d := *row.DeltaNs - 100*ms; d < -ms/2 || d > ms/2 {
		t.Fatalf("delta %d ns, want 100 ms within histogram precision", *row.DeltaNs)
	}
	c, _ = report.Compare(mk("slow", 100, 40), base)
	if c.Row("full", domain.Groww, domain.MetricRTT, 0.5).Verdict != report.VerdictDecrease {
		t.Fatal("want decrease")
	}
	c, _ = report.Compare(base, mk("same", 0, 40))
	if c.Row("full", domain.Groww, domain.MetricRTT, 0.5).Verdict != report.VerdictNoChange {
		t.Fatal("want no change")
	}
	// Too few samples for an interval: the verdict is unknown, not "no change".
	c, _ = report.Compare(mk("a", 0, 3), mk("b", 100, 3))
	if row := c.Row("full", domain.Groww, domain.MetricRTT, 0.5); row.Verdict != report.VerdictUnknown || row.DeltaNs == nil {
		t.Fatalf("row %+v", row)
	}
	// No timestamps at all: the age delta is unknown, not zero.
	if row := c.Row("full", domain.Groww, domain.MetricQuoteAge, 0.5); row == nil || row.DeltaNs != nil || row.Verdict != report.VerdictUnknown {
		t.Fatalf("age row %+v", row)
	}
	other := mk("other", 0, 40)
	other.Metadata.Transport = "loopback"
	c, _ = report.Compare(base, other)
	if len(c.Differences) != 1 || c.Differences[0] != "transport" {
		t.Fatalf("differences %v", c.Differences)
	}
	if !strings.Contains(report.CompareMarkdown(c), "The runs differ in: transport") {
		t.Fatal("markdown must name the difference")
	}
	bad := base
	bad.SchemaVersion = "benchmark_report/v0"
	if _, err := report.Compare(bad, base); domain.CodeOf(err) != domain.CodeUnsupportedSchema {
		t.Fatalf("schema: %v", err)
	}
}
