package engine_test

import (
	"context"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/fixture"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/engine"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/testkit"
)

const (
	ms  = int64(time.Millisecond)
	sec = int64(time.Second)
)

type harness struct {
	clk *clock.Virtual
	env *fixture.Env
	eng *engine.Engine
}

func newHarness(t *testing.T, scripts map[domain.BrokerID]fixture.BrokerScript) *harness {
	t.Helper()
	clk := clock.NewVirtual(testkit.Epoch)
	var bs []domain.BrokerID
	for b := range scripts {
		bs = append(bs, b)
	}
	env, err := fixture.NewEnv(clk, fixture.TransportSimulated, testkit.Scenario("t", scripts), testkit.Instrument(), bs, testkit.Epoch, 42)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(env.Close)
	return &harness{clk: clk, env: env, eng: &engine.Engine{Clock: clk, Env: env}}
}

func (h *harness) run(t *testing.T, ctx context.Context, brokers []domain.BrokerID, plans ...domain.ProbePlan) *engine.Result {
	t.Helper()
	res, err := h.eng.Run(ctx, engine.Spec{
		RunID: "t", Seed: 42, Brokers: domain.SortBrokers(brokers), Plans: plans,
		Instrument: testkit.Instrument(), Stagger: 100 * time.Millisecond, AuthHaltAfter: 3, BudgetUtilization: 1,
	})
	if err != nil {
		t.Fatal(err)
	}
	return res
}

func restOf(t *testing.T, res *engine.Result, b domain.BrokerID) engine.RESTResult {
	t.Helper()
	for _, r := range res.REST {
		if r.Broker == b {
			return r
		}
	}
	t.Fatalf("no REST result for %s", b)
	return engine.RESTResult{}
}

func countStatus(samples []domain.Sample, st domain.Status) int {
	n := 0
	for _, s := range samples {
		if s.Status == st {
			n++
		}
	}
	return n
}

// Every scheduled slot is either sent or counted under exactly one reason.
func assertCoverageIdentity(t *testing.T, r engine.RESTResult) {
	t.Helper()
	c := r.Coverage
	if c.Scheduled != int64(r.Plan.Slots()) {
		t.Fatalf("%s: scheduled %d, plan has %d slots", r.Broker, c.Scheduled, r.Plan.Slots())
	}
	if got := c.Sent + c.SkippedOverrun + c.SkippedBackoff + c.SkippedHalted + c.SkippedCanceled; got != c.Scheduled {
		t.Fatalf("%s: sent+skipped = %d, scheduled = %d: %+v", r.Broker, got, c.Scheduled, c)
	}
	if int64(len(r.Samples)) != c.Sent {
		t.Fatalf("%s: %d samples for %d sent", r.Broker, len(r.Samples), c.Sent)
	}
	for _, s := range r.Samples {
		if err := s.Validate(); err != nil {
			t.Fatalf("%s: invalid sample: %v", r.Broker, err)
		}
	}
}

func TestPairedSlotsExactTimingsAndPhases(t *testing.T) {
	latency := map[domain.BrokerID]time.Duration{domain.Dhan: 30 * time.Millisecond, domain.Zerodha: 40 * time.Millisecond}
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{
		domain.Dhan: testkit.Script(latency[domain.Dhan]), domain.Zerodha: testkit.Script(latency[domain.Zerodha]),
	})
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 4*time.Second, 20*time.Second)
	res := h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha, domain.Dhan}, plan)

	if got := res.Finished.Sub(res.Epoch); got > 24*time.Second {
		t.Fatalf("virtual run took %s, want at most the 24s window", got)
	}
	ranks := map[int]map[int64]bool{}
	firstCount := map[domain.BrokerID]int{}
	for _, b := range []domain.BrokerID{domain.Dhan, domain.Zerodha} {
		r := restOf(t, res, b)
		assertCoverageIdentity(t, r)
		if r.Coverage.Sent != 12 || r.Coverage.Measured != 10 || r.Coverage.OK != 10 {
			t.Fatalf("%s coverage %+v, want 12 sent, 10 measured, 10 ok", b, r.Coverage)
		}
		lat := latency[b].Nanoseconds()
		for _, s := range r.Samples {
			rank := (s.IntendedNs - int64(s.Slot)*2*sec) / (100 * ms)
			if rank != 0 && rank != 1 {
				t.Fatalf("%s slot %d: intended %dns is not slot time plus 0 or 1 stagger steps", b, s.Slot, s.IntendedNs)
			}
			if ranks[s.Slot] == nil {
				ranks[s.Slot] = map[int64]bool{}
			}
			ranks[s.Slot][rank] = true
			if rank == 0 {
				firstCount[b]++
			}
			if s.StartNs != s.IntendedNs {
				t.Fatalf("%s slot %d started %dns late", b, s.Slot, s.ScheduleLagNs())
			}
			if s.Warmup != (s.Slot < 2) {
				t.Fatalf("%s slot %d warmup=%v", b, s.Slot, s.Warmup)
			}
			if s.Status != domain.StatusOK || s.HTTPStatus == nil || *s.HTTPStatus != 200 {
				t.Fatalf("%s slot %d status %s", b, s.Slot, s.Status)
			}
			p := s.Phases
			if s.Slot == 0 {
				// First request: connect 5ms + TLS 10ms, then the latency.
				if p.ConnectNs == nil || *p.ConnectNs != 5*ms || p.TLSNs == nil || *p.TLSNs != 10*ms || *p.ConnReused {
					t.Fatalf("%s slot 0 phases %+v", b, p)
				}
				if s.RTTNs() != 15*ms+lat || *p.TTFBNs != 15*ms+lat {
					t.Fatalf("%s slot 0 rtt %d ttfb %d", b, s.RTTNs(), *p.TTFBNs)
				}
			} else {
				// Reused connection: handshake phases are unknown, not zero.
				if p.ConnectNs != nil || p.TLSNs != nil || !*p.ConnReused {
					t.Fatalf("%s slot %d phases %+v", b, s.Slot, p)
				}
				if s.RTTNs() != lat || *p.TTFBNs != lat {
					t.Fatalf("%s slot %d rtt %d, want exactly %d", b, s.Slot, s.RTTNs(), lat)
				}
			}
			if p.DNSNs != nil {
				t.Fatalf("%s: DNS was never resolved and must be unknown", b)
			}
			// Both brokers stamp whole seconds. The source time is 300ms
			// behind the request, floored to the second, so the age is
			// 1s + stagger + latency (plus the handshake on slot 0).
			age, ok := s.QuoteAgeNs()
			want := sec + rank*100*ms + s.RTTNs()
			if !ok || age != want {
				t.Fatalf("%s slot %d quote age %d (ok=%v), want %d", b, s.Slot, age, ok, want)
			}
		}
	}
	for slot, seen := range ranks {
		if len(seen) != 2 {
			t.Fatalf("slot %d: both brokers got the same position", slot)
		}
	}
	if firstCount[domain.Dhan] == 0 || firstCount[domain.Zerodha] == 0 {
		t.Fatalf("slot order was never shuffled: %v", firstCount)
	}
}

func TestSlowProbeSkipsOverrunSlotsInsteadOfBursting(t *testing.T) {
	script := testkit.Script(40 * time.Millisecond)
	script.REST.Faults = []fixture.RESTFault{{Kind: fixture.FaultHang, From: testkit.Dur(6 * time.Second), To: testkit.Dur(7 * time.Second)}}
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: script})
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 0, 20*time.Second)
	plan.Timeout = testkit.Dur(5 * time.Second)
	r := restOf(t, h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha}, plan), domain.Zerodha)

	assertCoverageIdentity(t, r)
	if r.Coverage.Sent != 8 || r.Coverage.SkippedOverrun != 2 || r.Coverage.OK != 7 {
		t.Fatalf("coverage %+v, want 8 sent, 7 ok and 2 overrun", r.Coverage)
	}
	bySlot := map[int]domain.Sample{}
	for i, s := range r.Samples {
		bySlot[s.Slot] = s
		if i > 0 && s.StartNs < r.Samples[i-1].EndNs {
			t.Fatalf("slot %d started before slot %d finished", s.Slot, r.Samples[i-1].Slot)
		}
	}
	if s := bySlot[3]; s.Status != domain.StatusTimeout || s.RTTNs() != 5*sec || s.HTTPStatus != nil {
		t.Fatalf("slot 3: status %s rtt %d http %v, want a 5s timeout without an HTTP status", s.Status, s.RTTNs(), s.HTTPStatus)
	}
	// Slots 4 (due 8s) and 5 (due 10s) were due while slot 3 was in flight
	// until 11s. They are skipped, not sent late.
	for _, k := range []int{4, 5} {
		if _, sent := bySlot[k]; sent {
			t.Fatalf("slot %d was due while slot 3 was still in flight and must be skipped", k)
		}
	}
	// Slot 6 is on time again, on a new connection because the hung one was
	// abandoned.
	if s := bySlot[6]; s.ScheduleLagNs() != 0 || s.RTTNs() != 55*ms || *s.Phases.ConnReused {
		t.Fatalf("slot 6: lag %d rtt %d reused %v", s.ScheduleLagNs(), s.RTTNs(), *s.Phases.ConnReused)
	}
	if a := h.env.Mock(domain.Zerodha).Audit(); a.BudgetViolations != 0 {
		t.Fatalf("the mock broker saw %d budget violations", a.BudgetViolations)
	}
}

func TestRateLimitedHonoursRetryAfter(t *testing.T) {
	script := testkit.Script(40 * time.Millisecond)
	script.REST.Faults = []fixture.RESTFault{{
		Kind: fixture.FaultRateLimited, From: testkit.Dur(4 * time.Second), To: testkit.Dur(5 * time.Second), RetryAfter: testkit.Dur(5 * time.Second),
	}}
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: script})
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 0, 30*time.Second)
	r := restOf(t, h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha}, plan), domain.Zerodha)

	assertCoverageIdentity(t, r)
	// 429 at 4s with Retry-After 5 blocks until 9.04s: the slots at 6s and 8s
	// are skipped, the slot at 10s is sent again.
	if r.Coverage.Sent != 13 || r.Coverage.SkippedBackoff != 2 {
		t.Fatalf("coverage %+v, want 13 sent and 2 skipped for backoff", r.Coverage)
	}
	if n := countStatus(r.Samples, domain.StatusRateLimited); n != 1 {
		t.Fatalf("%d rate_limited samples, want 1", n)
	}
	for _, s := range r.Samples {
		if s.Slot == 3 || s.Slot == 4 {
			t.Fatalf("slot %d was sent during the Retry-After pause", s.Slot)
		}
		if s.Status == domain.StatusRateLimited && (s.HTTPStatus == nil || *s.HTTPStatus != 429) {
			t.Fatal("rate_limited sample without HTTP 429")
		}
	}
}

func TestRateLimitedWithoutHintBacksOffExponentially(t *testing.T) {
	script := testkit.Script(40 * time.Millisecond)
	script.REST.Faults = []fixture.RESTFault{{Kind: fixture.FaultRateLimited, From: testkit.Dur(4 * time.Second), To: testkit.Dur(9 * time.Second)}}
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: script})
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 0, 30*time.Second)
	r := restOf(t, h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha}, plan), domain.Zerodha)

	assertCoverageIdentity(t, r)
	// 429 at 4s: pause 2s (slot at 6s skipped). 429 again at 8s: pause 4s
	// (slots at 10s and 12s skipped). The slot at 14s succeeds.
	if n := countStatus(r.Samples, domain.StatusRateLimited); n != 2 {
		t.Fatalf("%d rate_limited samples, want 2", n)
	}
	if r.Coverage.Sent != 12 || r.Coverage.SkippedBackoff != 3 {
		t.Fatalf("coverage %+v, want 12 sent and 3 skipped for backoff", r.Coverage)
	}
}

func TestRepeatedAuthFailuresHaltOnlyThatBroker(t *testing.T) {
	bad := testkit.Script(40 * time.Millisecond)
	bad.REST.Faults = []fixture.RESTFault{{Kind: fixture.FaultAuthError, From: testkit.Dur(6 * time.Second)}}
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: bad, domain.Dhan: testkit.Script(30 * time.Millisecond)})
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 0, 20*time.Second)
	res := h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha, domain.Dhan}, plan)

	z := restOf(t, res, domain.Zerodha)
	assertCoverageIdentity(t, z)
	if !z.Halted || z.HaltReason == "" {
		t.Fatal("zerodha should have failed closed")
	}
	if n := countStatus(z.Samples, domain.StatusAuthError); n != 3 {
		t.Fatalf("%d auth_error samples, want exactly 3 before halting", n)
	}
	if z.Coverage.Sent != 6 || z.Coverage.SkippedHalted != 4 {
		t.Fatalf("zerodha coverage %+v, want 6 sent and 4 skipped after the halt", z.Coverage)
	}
	if n := countStatus(z.Samples, domain.StatusRateLimited); n != 0 {
		t.Fatal("auth failures must not be classified as rate limiting")
	}
	d := restOf(t, res, domain.Dhan)
	if d.Halted || d.Coverage.OK != 10 {
		t.Fatalf("dhan must be unaffected: halted=%v coverage=%+v", d.Halted, d.Coverage)
	}
}

func TestCancelYieldsPartialResult(t *testing.T) {
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: testkit.Script(40 * time.Millisecond)})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	h.clk.Go(func() {
		_ = h.clk.Sleep(context.Background(), 9*time.Second)
		cancel()
	})
	plan := testkit.RESTPlan("full", domain.OpQuoteFull, 2*time.Second, 0, 20*time.Second)
	res := h.run(t, ctx, []domain.BrokerID{domain.Zerodha}, plan)
	if !res.Canceled {
		t.Fatal("result should be marked canceled")
	}
	r := restOf(t, res, domain.Zerodha)
	assertCoverageIdentity(t, r)
	if r.Coverage.Sent != 5 || r.Coverage.SkippedCanceled != 5 {
		t.Fatalf("coverage %+v, want 5 sent and 5 canceled", r.Coverage)
	}
}

// Plans that share a broker's rate group share its limiter.
func TestPlansShareTheRateGroup(t *testing.T) {
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: testkit.Script(40 * time.Millisecond)})
	ltp := testkit.RESTPlan("ltp", domain.OpQuoteLTP, 4*time.Second, 0, 40*time.Second)
	full := testkit.RESTPlan("full", domain.OpQuoteFull, 4*time.Second, 0, 40*time.Second)
	full.Phase = testkit.Dur(2 * time.Second)
	res := h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha}, ltp, full)

	if len(res.Groups) != 1 || res.Groups[0].Group != "quote" || res.Groups[0].Grants != 20 {
		t.Fatalf("groups %+v, want one shared quote group with 20 grants", res.Groups)
	}
	for _, b := range append(res.Groups[0].Documented, res.Groups[0].Enforced...) {
		if b.MaxObserved > b.Budget.Max {
			t.Fatalf("budget %+v exceeded: %d", b.Budget, b.MaxObserved)
		}
	}
	audit := h.env.Mock(domain.Zerodha).Audit()
	if audit.BudgetViolations != 0 || len(audit.Arrivals["quote"]) != 20 {
		t.Fatalf("mock saw %d violations and %d quote requests", audit.BudgetViolations, len(audit.Arrivals["quote"]))
	}
}

// A schedule that cannot fit the enforced budget is refused before anything
// is sent.
func TestPreflightRejectsScheduleBeyondBudget(t *testing.T) {
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: testkit.Script(40 * time.Millisecond)})
	spec := engine.Spec{
		RunID: "t", Seed: 42, Brokers: []domain.BrokerID{domain.Zerodha}, Instrument: testkit.Instrument(),
		Stagger: 100 * time.Millisecond, AuthHaltAfter: 3, BudgetUtilization: 0.5,
		// Zerodha documents 1 quote request per second; at 50% utilization
		// the client allows itself one per 2s, so 1 per 1.5s is too fast.
		Plans: []domain.ProbePlan{testkit.RESTPlan("full", domain.OpQuoteFull, 1500*time.Millisecond, 0, 15*time.Second)},
	}
	if _, err := h.eng.Run(context.Background(), spec); domain.CodeOf(err) != domain.CodeRateBudgetExceeded {
		t.Fatalf("error %v, want %s", err, domain.CodeRateBudgetExceeded)
	}
	if a := h.env.Mock(domain.Zerodha).Audit(); a.Requests != 0 {
		t.Fatalf("%d requests were sent by a rejected run", a.Requests)
	}

	// Two plans that are each slow enough but collide in the shared group.
	spec.Plans = []domain.ProbePlan{
		testkit.RESTPlan("ltp", domain.OpQuoteLTP, 4*time.Second, 0, 16*time.Second),
		testkit.RESTPlan("full", domain.OpQuoteFull, 4*time.Second, 0, 16*time.Second),
	}
	if err := engine.Preflight(spec); domain.CodeOf(err) != domain.CodeRateBudgetExceeded {
		t.Fatalf("colliding plans: error %v, want %s", err, domain.CodeRateBudgetExceeded)
	}
	spec.Plans[1].Phase = testkit.Dur(2 * time.Second)
	if err := engine.Preflight(spec); err != nil {
		t.Fatalf("interleaved plans should fit: %v", err)
	}
	res, err := h.eng.Run(context.Background(), spec)
	if err != nil {
		t.Fatal(err)
	}
	g := res.Groups[0]
	if g.Enforced[0].Budget.Window != 2*time.Second || g.Enforced[0].MaxObserved != 1 || g.Documented[0].MaxObserved != 1 {
		t.Fatalf("usage %+v", g)
	}
	for _, r := range res.REST {
		for _, s := range r.Samples {
			if s.ScheduleLagNs() != 0 {
				t.Fatalf("%s slot %d ran %dns late although the schedule fits", r.Plan.ID, s.Slot, s.ScheduleLagNs())
			}
		}
	}
}

func streamOf(t *testing.T, res *engine.Result, b domain.BrokerID) engine.StreamResult {
	t.Helper()
	for _, s := range res.Streams {
		if s.Broker == b {
			return s
		}
	}
	t.Fatalf("no stream result for %s", b)
	return engine.StreamResult{}
}

func TestStreamReconnectAndRecovery(t *testing.T) {
	script := testkit.Script(40 * time.Millisecond)
	script.Stream.Faults = []fixture.StreamFault{
		{Kind: fixture.FaultDrop, At: testkit.Dur(10 * time.Second)},
		{Kind: fixture.FaultStall, At: testkit.Dur(20 * time.Second), Duration: testkit.Dur(8 * time.Second)},
		{Kind: fixture.FaultDrop, At: testkit.Dur(40 * time.Second)},
		{Kind: fixture.FaultRejectHandshake, At: testkit.Dur(40 * time.Second), Duration: testkit.Dur(2500 * time.Millisecond), Status: 503},
	}
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: script})
	plan := testkit.StreamPlan("ticks", 2*time.Second, 60*time.Second, 3*time.Second)
	s := streamOf(t, h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha}, plan), domain.Zerodha)

	// Ticks are generated every 500ms and delivered 20ms later.
	if len(s.Ticks) != 97 {
		t.Fatalf("%d ticks, want 97", len(s.Ticks))
	}
	warm, missed := 0, int64(0)
	for i, tk := range s.Ticks {
		if tk.Warmup {
			warm++
		}
		if tk.SourceTsUnixNs == nil || tk.ObservedAtUnixNs-*tk.SourceTsUnixNs != 20*ms {
			t.Fatalf("tick %d: age is not exactly the 20ms delivery delay", i)
		}
		if i > 0 {
			missed += *tk.Seq - *s.Ticks[i-1].Seq - 1
		}
	}
	if warm != 3 {
		t.Fatalf("%d warmup ticks, want 3", warm)
	}
	if missed != 26 {
		t.Fatalf("%d ticks missed across outages, want 26", missed)
	}

	type want struct {
		cause                string
		detected, last, recv int64
		attempts             int
	}
	wants := []want{
		// Dropped at 10s; first tick after reconnecting arrives at 10.52s.
		{engine.CauseClosed, 10 * sec, 9520 * ms, 10520 * ms, 1},
		// Silent from 19.52s; declared stale 3s later; the first reconnect
		// also sees nothing; ticks resume at 28.02s.
		{engine.CauseStalled, 22520 * ms, 19520 * ms, 28020 * ms, 2},
		// Dropped at 40s; three handshakes are refused with 503 while backing
		// off 0.5s, 1s and 2s; the fourth succeeds.
		{engine.CauseClosed, 40 * sec, 39520 * ms, 44520 * ms, 4},
	}
	if len(s.Outages) != len(wants) {
		t.Fatalf("%d outages, want %d: %+v", len(s.Outages), len(wants), s.Outages)
	}
	for i, w := range wants {
		o := s.Outages[i]
		if o.Cause != w.cause || o.DetectedNs != w.detected || *o.LastTickNs != w.last || o.RecoveredNs == nil || *o.RecoveredNs != w.recv || o.Attempts != w.attempts {
			t.Fatalf("outage %d = {%s detected=%d last=%d recovered=%v attempts=%d}, want %+v",
				i, o.Cause, o.DetectedNs, *o.LastTickNs, o.RecoveredNs, o.Attempts, w)
		}
	}

	okN, rejected := 0, 0
	for i, a := range s.Attempts {
		switch a.Status {
		case domain.StatusOK:
			okN++
		case domain.StatusServerError:
			rejected++
			if a.HTTPStatus == nil || *a.HTTPStatus != 503 {
				t.Fatalf("attempt %d: rejected without HTTP 503", i)
			}
		default:
			t.Fatalf("attempt %d: unexpected status %s", i, a.Status)
		}
		// Connection attempts respect the 1-per-second budget.
		if i > 0 && a.StartNs-s.Attempts[i-1].StartNs < sec {
			t.Fatalf("attempts %d and %d are %dns apart", i-1, i, a.StartNs-s.Attempts[i-1].StartNs)
		}
	}
	if okN != 5 || rejected != 3 {
		t.Fatalf("%d successful and %d rejected handshakes, want 5 and 3", okN, rejected)
	}
}

func TestStreamOutageAtWindowEndIsUnrecoveredNotInvented(t *testing.T) {
	script := testkit.Script(40 * time.Millisecond)
	script.Stream.Faults = []fixture.StreamFault{
		{Kind: fixture.FaultDrop, At: testkit.Dur(10 * time.Second)},
		{Kind: fixture.FaultRejectHandshake, At: testkit.Dur(10 * time.Second), Duration: testkit.Dur(time.Hour), Status: 503},
	}
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: script})
	plan := testkit.StreamPlan("ticks", 0, 20*time.Second, 3*time.Second)
	s := streamOf(t, h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha}, plan), domain.Zerodha)
	if len(s.Outages) != 1 {
		t.Fatalf("%d outages, want 1", len(s.Outages))
	}
	if o := s.Outages[0]; o.RecoveredNs != nil || o.Attempts < 3 {
		t.Fatalf("outage %+v: recovery must stay unknown when the window ends first", o)
	}
}

func TestStreamAuthFailureHalts(t *testing.T) {
	script := testkit.Script(40 * time.Millisecond)
	script.Stream.Faults = []fixture.StreamFault{
		{Kind: fixture.FaultRejectHandshake, At: 0, Duration: testkit.Dur(time.Hour), Status: 401},
	}
	h := newHarness(t, map[domain.BrokerID]fixture.BrokerScript{domain.Zerodha: script})
	plan := testkit.StreamPlan("ticks", 0, 60*time.Second, 3*time.Second)
	s := streamOf(t, h.run(t, context.Background(), []domain.BrokerID{domain.Zerodha}, plan), domain.Zerodha)
	if !s.Halted || len(s.Attempts) != 3 {
		t.Fatalf("halted=%v after %d attempts, want a halt after exactly 3", s.Halted, len(s.Attempts))
	}
	for _, a := range s.Attempts {
		if a.Status != domain.StatusAuthError {
			t.Fatalf("attempt status %s, want auth_error", a.Status)
		}
	}
}
