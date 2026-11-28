package acceptance

import (
	"bytes"
	"crypto/sha256"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/fixture"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/live"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/app"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/config"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/ratelimit"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/report"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/store"
)

// Tolerances for detecting the injected delay.
const (
	// SimulatedTolerance covers the three-significant-figure precision of
	// the HDR histogram; virtual time adds no error of its own.
	SimulatedTolerance = time.Millisecond
	// LoopbackTolerance covers scheduling noise on a shared machine.
	LoopbackTolerance = 25 * time.Millisecond
	injectedDelay     = 100 * time.Millisecond
	delayedBroker     = domain.Groww
)

var simulatedRuns = []string{"baseline", "delay-100ms", "faults", "missing-timestamps", "ws-reconnect"}

func abs(v int64) int64 {
	if v < 0 {
		return -v
	}
	return v
}

func restPlan(s report.Summary, id string) (report.RESTPlan, error) {
	for _, p := range s.REST {
		if p.Plan.ID == id {
			return p, nil
		}
	}
	return report.RESTPlan{}, fmt.Errorf("run %s has no REST plan %q", s.Metadata.RunID, id)
}

func restBroker(s report.Summary, plan string, b domain.BrokerID) (report.RESTBroker, error) {
	p, err := restPlan(s, plan)
	if err != nil {
		return report.RESTBroker{}, err
	}
	for _, x := range p.Brokers {
		if x.Broker == b {
			return x, nil
		}
	}
	return report.RESTBroker{}, fmt.Errorf("plan %s has no broker %s", plan, b)
}

func streamBroker(s report.Summary, plan string, b domain.BrokerID) (report.StreamBroker, error) {
	for _, p := range s.Streams {
		if p.Plan.ID != plan {
			continue
		}
		for _, x := range p.Brokers {
			if x.Broker == b {
				return x, nil
			}
		}
	}
	return report.StreamBroker{}, fmt.Errorf("run %s has no stream %s for broker %s", s.Metadata.RunID, plan, b)
}

// unknownMetric reports whether a metric is entirely unknown: no samples and
// no value anywhere that could be mistaken for a measurement.
func unknownMetric(m *domain.PercentileSummary) bool {
	return m != nil && m.Count == 0 && m.MinNs == nil && m.MaxNs == nil && m.MeanNs == nil &&
		m.P50.ValueNs == nil && m.P95.ValueNs == nil && m.P99.ValueNs == nil
}

// checkShift compares two runs and requires the delayed broker to move by
// the injected delay and every other broker to stay put, within tol.
func checkShift(e *evidence, base, cand report.Summary, plans []string, quantiles []float64, tol time.Duration, strictVerdict bool) error {
	cmp, err := report.Compare(base, cand)
	if err != nil {
		return err
	}
	for _, plan := range plans {
		p, err := restPlan(base, plan)
		if err != nil {
			return err
		}
		for _, b := range p.Brokers {
			for _, q := range quantiles {
				row := cmp.Row(plan, b.Broker, domain.MetricRTT, q)
				if row == nil || row.DeltaNs == nil {
					return fmt.Errorf("%s/%s: no rtt delta at quantile %.2f", plan, b.Broker, q)
				}
				want, verdict := int64(0), report.VerdictNoChange
				if b.Broker == delayedBroker {
					want, verdict = injectedDelay.Nanoseconds(), report.VerdictIncrease
				}
				if off := abs(*row.DeltaNs - want); off > tol.Nanoseconds() {
					return fmt.Errorf("%s/%s p%.0f: rtt moved by %s, want %s within %s",
						plan, b.Broker, 100*q, time.Duration(*row.DeltaNs), time.Duration(want), tol)
				}
				// The verdict compares confidence intervals. With a 2% tail
				// the interval of p99 is wide at this sample size, so an
				// honest "no significant change" is accepted there; the
				// shift itself is still asserted above.
				if (strictVerdict || b.Broker == delayedBroker) && row.Verdict != verdict &&
					!(q > 0.95 && row.Verdict == report.VerdictNoChange) {
					return fmt.Errorf("%s/%s p%.0f: verdict %s, want %s", plan, b.Broker, 100*q, row.Verdict, verdict)
				}
				e.add(fmt.Sprintf("%s/%s rtt p%.0f", plan, b.Broker, 100*q), "baseline %s, candidate %s, delta %s (n=%d and %d), verdict %s",
					report.FormatNs(*row.BaselineNs), report.FormatNs(*row.CandidateNs), report.FormatNs(*row.DeltaNs), row.BaselineN, row.CandidateN, row.Verdict)
			}
		}
	}
	return nil
}

func checkDelay(r *runner, e *evidence) error {
	base, err := r.run("baseline")
	if err != nil {
		return err
	}
	cand, err := r.run("delay-100ms")
	if err != nil {
		return err
	}
	e.add("injected", "%s added to every %s REST response; tolerance %s", injectedDelay, delayedBroker, SimulatedTolerance)
	return checkShift(e, base.Summary, cand.Summary, []string{"rest-full", "rest-ltp"}, []float64{0.50, 0.95, 0.99}, SimulatedTolerance, true)
}

// auditBudgets checks a run three ways: the client's own accounting, the
// mock broker's refusal counter, and an independent recount of the times at
// which requests reached the mock.
func auditBudgets(e *evidence, out *app.Outcome) error {
	id := out.Summary.Metadata.RunID
	var requests, connects int64
	for _, u := range out.Summary.RateUsage {
		if u.Group == brokers.StreamGroup {
			connects += u.Requests
		} else {
			requests += u.Requests
		}
		for _, b := range u.Budgets {
			if !b.Within || b.PeakInEnforcedWindow > b.MaxRequests {
				return fmt.Errorf("%s: %s/%s granted %d requests in %s (enforced window: %d); the budget is %d",
					id, u.Broker, u.Group, b.PeakInWindow, b.Window.D(), b.PeakInEnforcedWindow, b.MaxRequests)
			}
		}
	}
	var arrived int
	for b, audit := range out.Audit {
		if audit.BudgetViolations != 0 {
			return fmt.Errorf("%s: the %s mock refused %d requests for exceeding its budget", id, b, audit.BudgetViolations)
		}
		a, err := brokers.Get(b)
		if err != nil {
			return err
		}
		for group, times := range audit.Arrivals {
			arrived += len(times)
			g, err := a.Profile().Group(group)
			if err != nil {
				return err
			}
			for _, bud := range g.Budgets {
				if n := ratelimit.MaxInWindow(times, bud.Window.D()); n > bud.MaxRequests {
					return fmt.Errorf("%s: %d requests reached the %s mock within %s; the documented budget is %d",
						id, n, b, bud.Window.D(), bud.MaxRequests)
				}
			}
		}
	}
	// Every grant became exactly one request at a mock, and nothing reached
	// a mock without a grant.
	if int64(arrived) != requests {
		return fmt.Errorf("%s: the client granted %d REST requests but the mocks received %d", id, requests, arrived)
	}
	e.add("run "+id, "%d REST requests granted by the client and %d received by the mocks, %d stream connection attempts, 0 budget violations",
		requests, arrived, connects)
	return nil
}

func checkThrottle(r *runner, e *evidence) error {
	for _, name := range simulatedRuns {
		out, err := r.run(name)
		if err != nil {
			return err
		}
		if err := auditBudgets(e, out); err != nil {
			return err
		}
	}
	out, _ := r.run("baseline")
	for _, u := range out.Summary.RateUsage {
		for _, b := range u.Budgets {
			e.add(fmt.Sprintf("baseline %s/%s", u.Broker, u.Group), "documented %d per %s, enforced %d per %s, peak %d in the enforced window",
				b.MaxRequests, b.Window.D(), b.MaxRequests, b.EnforcedWindow.D(), b.PeakInEnforcedWindow)
		}
	}
	// A plan that asks for more than the budget is refused before it starts.
	err := r.resolve("baseline", "", func(c *config.Config) { c.Plans[0].Rate.Per = domain.Duration(time.Second) })
	return wantCode(e, "plan at 1 request per second per broker", err, domain.CodeRateBudgetExceeded)
}

func checkMissingTs(r *runner, e *evidence) error {
	out, err := r.run("missing-timestamps")
	if err != nil {
		return err
	}
	s := out.Summary
	for _, b := range s.Metadata.Brokers {
		rb, err := restBroker(s, "rest-full", b.Broker)
		if err != nil {
			return err
		}
		st, age := rb.SourceTs, rb.Metric(domain.MetricQuoteAge)
		if st.Present+st.Missing+st.Invalid != rb.Coverage.OK {
			return fmt.Errorf("%s: present %d + missing %d + invalid %d does not account for %d successful responses",
				b.Broker, st.Present, st.Missing, st.Invalid, rb.Coverage.OK)
		}
		if age == nil || age.Count != st.Present {
			return fmt.Errorf("%s: quote_age has a sample count that differs from the %d timestamps present", b.Broker, st.Present)
		}
		if rtt := rb.Metric(domain.MetricRTT); rtt == nil || rtt.Count != rb.Coverage.OK {
			return fmt.Errorf("%s: responses without a timestamp must still count towards rtt", b.Broker)
		}
		var want string
		switch b.Broker {
		case domain.Dhan:
			want = "all missing"
			if st.Present != 0 || st.Missing != rb.Coverage.OK || !unknownMetric(age) {
				return fmt.Errorf("dhan: every timestamp was omitted, yet quote_age is not entirely unknown: %+v", st)
			}
			if strings.Contains(string(out.Metrics), `brokerbench_quote_age_seconds_count{broker="dhan"`) {
				return errors.New("dhan: a quote age was exported to Prometheus although no timestamp was received")
			}
		case domain.Groww:
			want = "every fourth missing"
			if st.Missing == 0 || st.Present == 0 || st.Invalid != 0 {
				return fmt.Errorf("groww: want some timestamps missing and some present, got %+v", st)
			}
		case domain.Upstox:
			want = "invalid for two minutes"
			if st.Invalid == 0 || st.Missing != 0 || st.Present == 0 {
				return fmt.Errorf("upstox: want some timestamps invalid, got %+v", st)
			}
		default:
			want = "all present"
			if st.Missing != 0 || st.Invalid != 0 {
				return fmt.Errorf("%s: no timestamp fault was scripted, got %+v", b.Broker, st)
			}
		}
		e.add("rest-full/"+string(b.Broker), "scripted: %s; present %d, missing %d, invalid %d; quote_age n=%d, p50 %s; rtt n=%d",
			want, st.Present, st.Missing, st.Invalid, age.Count, nsOrUnknown(age.P50.ValueNs), rb.Coverage.OK)

		sb, err := streamBroker(s, "ws-ticks", b.Broker)
		if err != nil {
			return err
		}
		tickAge := sb.Metric(domain.MetricTickAge)
		if b.Broker == domain.Upstox {
			if sb.Ticks == 0 || sb.TicksNoSourceTs != sb.Ticks || !unknownMetric(tickAge) {
				return fmt.Errorf("upstox stream: ticks carried no timestamp, yet tick_age is not entirely unknown")
			}
		} else if sb.TicksNoSourceTs != 0 || tickAge == nil || tickAge.Count != sb.Ticks {
			return fmt.Errorf("%s stream: every tick carried a timestamp, yet tick_age covers %d of %d", b.Broker, tickAge.Count, sb.Ticks)
		}
		e.add("ws-ticks/"+string(b.Broker), "%d ticks, %d without a source timestamp; tick_age n=%d, p50 %s",
			sb.Ticks, sb.TicksNoSourceTs, tickAge.Count, nsOrUnknown(tickAge.P50.ValueNs))
	}
	return nil
}

func nsOrUnknown(v *int64) string {
	if v == nil {
		return "n/a (unknown)"
	}
	return report.FormatNs(*v)
}

func checkClassification(r *runner, e *evidence) error {
	out, err := r.run("faults")
	if err != nil {
		return err
	}
	get := func(b domain.BrokerID) (report.RESTBroker, error) { return restBroker(out.Summary, "rest-full", b) }
	series := func(b domain.BrokerID, st domain.Status) bool {
		return strings.Contains(string(out.Metrics),
			fmt.Sprintf(`brokerbench_requests_total{broker="%s",operation="quote_full",plan="rest-full",status="%s"}`, b, st))
	}

	up, err := get(domain.Upstox)
	if err != nil {
		return err
	}
	if up.RateLimited == 0 || up.AuthErrors != 0 || up.Halted || up.Coverage.SkippedBackoff == 0 {
		return fmt.Errorf("upstox was scripted to return 429: want rate_limited > 0, no auth errors, a backoff and no halt; got %v, halted=%v, coverage %+v",
			up.StatusCounts, up.Halted, up.Coverage)
	}
	if !series(domain.Upstox, domain.StatusRateLimited) || series(domain.Upstox, domain.StatusAuthError) {
		return errors.New("upstox: Prometheus series do not show rate limiting as its own status")
	}
	e.add("upstox (HTTP 429 scripted)", "statuses %v; %d slots skipped during backoff; not halted", up.StatusCounts, up.Coverage.SkippedBackoff)

	gr, err := get(domain.Groww)
	if err != nil {
		return err
	}
	// Warm-up is over long before the credential expires, so all three
	// failures are measured.
	if gr.AuthErrors != int64(config.DefaultAuthHaltAfter) || gr.RateLimited != 0 || !gr.Halted || gr.Coverage.SkippedHalted == 0 || gr.Coverage.SkippedBackoff != 0 {
		return fmt.Errorf("groww was scripted to return 401: want exactly %d auth errors, then a halt, and no rate limiting or backoff; got %v, halted=%v, coverage %+v",
			config.DefaultAuthHaltAfter, gr.StatusCounts, gr.Halted, gr.Coverage)
	}
	if !series(domain.Groww, domain.StatusAuthError) || series(domain.Groww, domain.StatusRateLimited) {
		return errors.New("groww: Prometheus series do not show the auth failure as its own status")
	}
	e.add("groww (HTTP 401 scripted)", "statuses %v; halted: %s; %d slots not sent after the halt", gr.StatusCounts, gr.HaltReason, gr.Coverage.SkippedHalted)

	dh, err := get(domain.Dhan)
	if err != nil {
		return err
	}
	if dh.StatusCounts[domain.StatusServerError] == 0 || dh.RateLimited != 0 || dh.AuthErrors != 0 || dh.Halted {
		return fmt.Errorf("dhan was scripted to return 5xx: got %v", dh.StatusCounts)
	}
	e.add("dhan (HTTP 500 scripted)", "statuses %v", dh.StatusCounts)

	ze, err := get(domain.Zerodha)
	if err != nil {
		return err
	}
	if ze.StatusCounts[domain.StatusTimeout] == 0 || ze.StatusCounts[domain.StatusMalformedResponse] == 0 || ze.RateLimited != 0 || ze.AuthErrors != 0 {
		return fmt.Errorf("zerodha was scripted to hang and to send malformed bodies: got %v", ze.StatusCounts)
	}
	e.add("zerodha (hang and malformed bodies scripted)", "statuses %v; %d slots skipped as overrun", ze.StatusCounts, ze.Coverage.SkippedOverrun)

	for _, b := range []report.RESTBroker{up, gr, dh, ze} {
		var total int64
		for _, n := range b.StatusCounts {
			total += n
		}
		if total != b.Coverage.Measured || b.ErrorRate.Count != b.Coverage.Measured-b.Coverage.OK {
			return fmt.Errorf("%s: status counts do not add up to the %d measured requests", b.Broker, b.Coverage.Measured)
		}
	}
	return nil
}

func checkEquivalence(r *runner, e *evidence) error {
	out, err := r.run("baseline")
	if err != nil {
		return err
	}
	s := out.Summary
	if len(s.REST) != 2 {
		return fmt.Errorf("want 2 REST plans in the baseline, got %d", len(s.REST))
	}
	for _, p := range s.REST {
		n := len(p.Brokers)
		if n != len(s.Metadata.Brokers) {
			return fmt.Errorf("plan %s reports %d of %d brokers", p.Plan.ID, n, len(s.Metadata.Brokers))
		}
		if len(p.Equivalence) < 3+n {
			return fmt.Errorf("plan %s does not state how its endpoints are equivalent", p.Plan.ID)
		}
		slots := int64(p.Plan.Window.Duration.D() / p.Plan.Rate.Interval())
		for _, b := range p.Brokers {
			c := b.Coverage
			if c.Scheduled != c.Sent+c.SkippedOverrun+c.SkippedBackoff+c.SkippedHalted+c.SkippedCanceled {
				return fmt.Errorf("%s/%s: scheduled slots are not all accounted for: %+v", p.Plan.ID, b.Broker, c)
			}
			rtt := b.Metric(domain.MetricRTT)
			if rtt == nil || rtt.Count != c.OK || c.ScheduledMeasured != slots || c.OK != slots {
				return fmt.Errorf("%s/%s: want %d measured slots, all successful and all in rtt; got coverage %+v", p.Plan.ID, b.Broker, slots, c)
			}
			if !rtt.P50.Reliable || !rtt.P95.Reliable || !rtt.P99.Reliable {
				return fmt.Errorf("%s/%s: %d samples should make p50, p95 and p99 reliable", p.Plan.ID, b.Broker, rtt.Count)
			}
			e.add(fmt.Sprintf("%s/%s", p.Plan.ID, b.Broker), "%s; n=%d of %d slots; p50 %s, p95 %s, p99 %s; error rate %d/%d",
				b.Endpoint, rtt.Count, c.ScheduledMeasured, report.FormatNs(*rtt.P50.ValueNs), report.FormatNs(*rtt.P95.ValueNs),
				report.FormatNs(*rtt.P99.ValueNs), b.ErrorRate.Count, b.ErrorRate.Total)
		}
		pairs := n * (n - 1) / 2
		var rttPairs, agePairs int
		for _, c := range p.Comparisons {
			switch c.Metric {
			case domain.MetricRTT:
				rttPairs++
				if c.Pairs != slots {
					return fmt.Errorf("%s: %s vs %s compared on %d pairs, want all %d slots", p.Plan.ID, c.A, c.B, c.Pairs, slots)
				}
			case domain.MetricQuoteAge:
				agePairs++
			}
		}
		if rttPairs != pairs || agePairs+len(p.NotCompared) != pairs {
			return fmt.Errorf("%s: want %d rtt comparisons and %d age comparisons or refusals; got %d and %d+%d",
				p.Plan.ID, pairs, pairs, rttPairs, agePairs, len(p.NotCompared))
		}
		for _, nc := range p.NotCompared {
			if nc.Reason == "" {
				return fmt.Errorf("%s: a comparison was skipped without a reason", p.Plan.ID)
			}
		}
		e.add(p.Plan.ID+" comparisons", "%d paired rtt comparisons on %d pairs each; quote age compared for %d pairs and refused for %d (different kind or resolution of source timestamp)",
			rttPairs, slots, agePairs, len(p.NotCompared))
	}
	return nil
}

func checkStreamRecovery(r *runner, e *evidence) error {
	out, err := r.run("ws-reconnect")
	if err != nil {
		return err
	}
	s := out.Summary
	type want struct {
		outages, unrecovered int
		cause                string
		minAttempts          int
		minBlackout          time.Duration
	}
	wants := map[domain.BrokerID]want{
		domain.Dhan:    {2, 0, "closed", 1, 0},
		domain.Groww:   {1, 0, "stalled", 1, 20 * time.Second},
		domain.Upstox:  {1, 0, "closed", 2, 6 * time.Second},
		domain.Zerodha: {1, 1, "closed", 2, 0},
	}
	for _, b := range s.Metadata.Brokers {
		sb, err := streamBroker(s, "ws-ticks", b.Broker)
		if err != nil {
			return err
		}
		w := wants[b.Broker]
		if len(sb.Outages) != w.outages || int(sb.UnrecoveredOutages) != w.unrecovered {
			return fmt.Errorf("%s: %d outages (%d unrecovered), want %d (%d)", b.Broker, len(sb.Outages), sb.UnrecoveredOutages, w.outages, w.unrecovered)
		}
		rec := sb.Metric(domain.MetricWSRecovery)
		if rec == nil || rec.Count != int64(w.outages-w.unrecovered) {
			return fmt.Errorf("%s: ws_recovery must hold exactly the recovered outages", b.Broker)
		}
		for i, o := range sb.Outages {
			if o.Cause != w.cause || o.Attempts < w.minAttempts {
				return fmt.Errorf("%s outage %d: cause %s after %d attempts, want %s after at least %d", b.Broker, i+1, o.Cause, o.Attempts, w.cause, w.minAttempts)
			}
			if w.unrecovered > 0 {
				if o.RecoveredNs != nil || o.RecoveryNs != nil || o.BlackoutNs != nil {
					return fmt.Errorf("%s outage %d never recovered, yet a recovery time was reported", b.Broker, i+1)
				}
				e.add(fmt.Sprintf("%s outage %d", b.Broker, i+1), "%s, %d reconnect attempts, recovery unknown (window ended first)", o.Cause, o.Attempts)
				continue
			}
			if o.RecoveryNs == nil || o.BlackoutNs == nil || *o.RecoveryNs <= 0 || *o.BlackoutNs < *o.RecoveryNs || *o.BlackoutNs < w.minBlackout.Nanoseconds() {
				return fmt.Errorf("%s outage %d: implausible recovery %s / blackout %s", b.Broker, i+1, nsOrUnknown(o.RecoveryNs), nsOrUnknown(o.BlackoutNs))
			}
			e.add(fmt.Sprintf("%s outage %d", b.Broker, i+1), "%s, %d reconnect attempt(s), recovered in %s, blackout %s",
				o.Cause, o.Attempts, report.FormatNs(*o.RecoveryNs), report.FormatNs(*o.BlackoutNs))
		}
		if sb.MissedTicks == nil || (w.outages > 0 && w.unrecovered == 0 && *sb.MissedTicks == 0) {
			return fmt.Errorf("%s: ticks generated during an outage must be counted as missed", b.Broker)
		}
	}
	found := false
	for _, c := range s.Caveats {
		found = found || (c.Code == report.CaveatUnrecoveredOutage && c.Scope == "ws-ticks/zerodha")
	}
	if !found {
		return errors.New("the unrecovered zerodha outage is not flagged as a caveat")
	}
	for _, u := range s.RateUsage {
		if u.Group != brokers.StreamGroup {
			continue
		}
		for _, b := range u.Budgets {
			if !b.Within {
				return fmt.Errorf("%s reconnected faster than %d per %s", u.Broker, b.MaxRequests, b.Window.D())
			}
		}
		e.add("reconnects "+string(u.Broker), "%d connection attempts, never more than %d per %s", u.Requests, u.Budgets[0].PeakInWindow, u.Budgets[0].Window.D())
	}
	return nil
}

func checkDeterminism(r *runner, e *evidence) error {
	var sums, metrics [2][]byte
	for i := range sums {
		out, err := r.fresh("baseline")
		if err != nil {
			return err
		}
		if sums[i], err = store.MarshalSummary(out.Summary); err != nil {
			return err
		}
		metrics[i] = out.Metrics
	}
	if !bytes.Equal(sums[0], sums[1]) {
		return errors.New("two runs of the baseline produced different summaries")
	}
	if !bytes.Equal(metrics[0], metrics[1]) {
		return errors.New("two runs of the baseline produced different Prometheus snapshots")
	}
	e.add("summary.json", "%d bytes, sha256 %x, identical across two runs", len(sums[0]), sha256.Sum256(sums[0]))
	e.add("metrics.prom", "%d bytes, sha256 %x, identical across two runs", len(metrics[0]), sha256.Sum256(metrics[0]))
	return nil
}

func checkRedaction(r *runner, e *evidence) error {
	out, err := r.run("faults")
	if err != nil {
		return err
	}
	var secrets []string
	for _, b := range domain.AllBrokers() {
		for _, v := range fixture.Credential(b) {
			secrets = append(secrets, v.Reveal())
		}
	}
	tmp, err := os.MkdirTemp("", "brokerbench-verify-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmp)
	dir, err := store.Save(tmp, store.Files{Summary: out.Summary, Metrics: out.Metrics, Forbidden: secrets}, false)
	if err != nil {
		return err
	}
	// Markers of request headers, credentials and broker response bodies.
	markers := append([]string{"Bearer ", "Authorization", "X-Kite-Version", "access-token", "ltp_paise", "last_price"}, secrets...)
	for _, name := range []string{store.SummaryFile, store.ReportFile, store.MetricsFile} {
		raw, err := os.ReadFile(filepath.Join(dir, name))
		if err != nil {
			return err
		}
		for _, m := range markers {
			if bytes.Contains(raw, []byte(m)) {
				return fmt.Errorf("%s contains %q", name, m[:min(len(m), 12)])
			}
		}
		e.add(name, "%d bytes; no credential value, request header or response field found (%d markers)", len(raw), len(markers))
	}
	if _, err := store.Load(dir); err != nil {
		return fmt.Errorf("the stored summary cannot be read back: %w", err)
	}
	// The store itself refuses to write a file that contains a secret.
	_, err = store.Save(tmp, store.Files{Summary: out.Summary, Metrics: out.Metrics, Forbidden: []string{out.Summary.Metadata.ConfigSHA256}}, true)
	if err := wantCode(e, "storing a file that contains a forbidden value", err, domain.CodeInternal); err != nil {
		return err
	}
	_, err = store.Save(tmp, store.Files{Summary: out.Summary, Metrics: out.Metrics}, false)
	return wantCode(e, "storing over an existing run", err, domain.CodeRunExists)
}

func checkInvalidInputs(r *runner, e *evidence) error {
	cases := []struct {
		what   string
		want   domain.ErrorCode
		mutate func(*config.Config)
	}{
		{"unknown configuration schema version", domain.CodeUnsupportedSchema, func(c *config.Config) { c.SchemaVersion = "run_config/v0" }},
		{"unknown plan schema version", domain.CodeUnsupportedSchema, func(c *config.Config) { c.Plans[0].SchemaVersion = "probe_plan/v9" }},
		{"malformed run identifier", domain.CodeInvalidInput, func(c *config.Config) { c.RunID = "Not A Valid ID" }},
		{"unknown broker", domain.CodeInvalidInput, func(c *config.Config) { c.Brokers = []domain.BrokerID{"nse"} }},
		{"zero-length window", domain.CodeInvalidInput, func(c *config.Config) { c.Plans[0].Window.Duration = 0 }},
		{"stagger wider than the slot", domain.CodeInvalidInput, func(c *config.Config) { c.Stagger = domain.Duration(2 * time.Second) }},
		{"instrument record that expired before the run", domain.CodeStaleInput, func(c *config.Config) {
			c.InstrumentID, c.Brokers = "SYN-NSE-EQ-0002", []domain.BrokerID{domain.Zerodha}
		}},
		{"auth session that expires before the run ends", domain.CodeStaleInput, func(c *config.Config) { c.Fixture.StartAt = "2035-12-31T23:30:00Z" }},
		{"instrument without identifiers for a broker", domain.CodeMissingCapability, func(c *config.Config) {
			c.InstrumentID, c.Brokers = "SYN-NSE-EQ-0002", []domain.BrokerID{domain.Dhan}
		}},
		{"scenario file that cannot be read", domain.CodeSourceUnavailable, func(c *config.Config) { c.Fixture.ScenarioFile = "../scenarios/does-not-exist.json" }},
		{"auth session without the market-data scope", domain.CodePermissionDenied, func(c *config.Config) { c.AuthSessionsFile = "../contracts/auth-sessions-no-scope.json" }},
		{"auth session source that cannot be read", domain.CodeSourceUnavailable, func(c *config.Config) { c.AuthSessionsFile = "../contracts/does-not-exist.json" }},
		{"paper mode", domain.CodeUnsupportedCapability, func(c *config.Config) { c.Mode = domain.ModePaper }},
	}
	for _, tc := range cases {
		if err := wantCode(e, tc.what, r.resolve("baseline", "", tc.mutate), tc.want); err != nil {
			return err
		}
	}
	// The unmodified configuration is accepted, so the rejections above are
	// caused by the mutations and nothing else.
	if err := r.resolve("baseline", "", func(*config.Config) {}); err != nil {
		return fmt.Errorf("the unmodified baseline was rejected: %w", err)
	}
	e.add("unmodified baseline", "accepted")
	return nil
}

type refuseAll struct{ calls int }

func (r *refuseAll) RoundTrip(*http.Request) (*http.Response, error) {
	r.calls++
	return nil, errors.New("the guard let a request through")
}

func checkFailClosed(r *runner, e *evidence) error {
	toLive := func(bs ...domain.BrokerID) func(*config.Config) {
		return func(c *config.Config) {
			c.Mode, c.Fixture, c.Live = domain.ModeLiveReadOnly, nil, &config.Live{MaxRequestsPerBroker: 100_000}
			c.Brokers = bs
			c.Plans = c.Plans[:2] // REST plans only
		}
	}
	liveMode := string(domain.ModeLiveReadOnly)
	withStream := func(c *config.Config) {
		plans := c.Plans
		toLive(domain.Zerodha)(c)
		c.Plans = plans
	}
	lowCap := func(c *config.Config) {
		toLive(domain.Zerodha)(c)
		c.Live.MaxRequestsPerBroker = 10
	}
	cases := []struct {
		what, mode string
		want       domain.ErrorCode
		mutate     func(*config.Config)
	}{
		{"live configuration while TRADING_MODE is unset", "", domain.CodePermissionDenied, toLive(domain.Zerodha)},
		{"fixture configuration while TRADING_MODE=live_read_only", liveMode, domain.CodePermissionDenied, func(*config.Config) {}},
		{"live run against an unverified broker (dhan)", liveMode, domain.CodeUnverifiedCapability, toLive(domain.Dhan)},
		{"live websocket plan", liveMode, domain.CodeUnsupportedCapability, withStream},
		{"live plan larger than its request cap", liveMode, domain.CodeRateBudgetExceeded, lowCap},
	}
	for _, tc := range cases {
		if err := wantCode(e, tc.what, r.resolve("baseline", tc.mode, tc.mutate), tc.want); err != nil {
			return err
		}
	}

	env := map[string]string{"TRADING_MODE": liveMode}
	opts := live.Options{
		Brokers: []domain.BrokerID{domain.Zerodha}, Operations: []domain.Operation{domain.OpQuoteFull},
		MaxRequestsPerBroker: 10, Getenv: func(k string) string { return env[k] },
	}
	_, err := live.New(opts)
	if err := wantCode(e, "live environment without the consent statement", err, domain.CodePermissionDenied); err != nil {
		return err
	}
	env[live.ConsentEnv] = live.ConsentValue
	_, err = live.New(opts)
	if err := wantCode(e, "live environment with consent but no credentials", err, domain.CodePermissionDenied); err != nil {
		return err
	}

	// The transport guard: anything but an allowlisted read on the exact
	// host is refused before any I/O.
	a, err := brokers.Get(domain.Zerodha)
	if err != nil {
		return err
	}
	inner := &refuseAll{}
	guard, err := probe.NewGuard(inner, a.Profile().LiveBaseURL, a.Profile())
	if err != nil {
		return err
	}
	for _, tc := range []struct {
		method, url string
		want        domain.ErrorCode
	}{
		{http.MethodPost, "https://api.kite.trade/orders/regular", domain.CodeWriteBlocked},
		{http.MethodDelete, "https://api.kite.trade/orders/regular/1", domain.CodeWriteBlocked},
		{http.MethodPost, "https://api.kite.trade/quote", domain.CodeWriteBlocked},
		{http.MethodGet, "https://api.kite.trade/user/margins", domain.CodeWriteBlocked},
		{http.MethodGet, "https://example.invalid/quote", domain.CodeHostNotAllowed},
		{http.MethodGet, "http://api.kite.trade/quote", domain.CodeHostNotAllowed},
	} {
		req, err := http.NewRequest(tc.method, tc.url, nil)
		if err != nil {
			return err
		}
		_, err = guard.RoundTrip(req)
		if err := wantCode(e, tc.method+" "+tc.url, err, tc.want); err != nil {
			return err
		}
	}
	if inner.calls != 0 {
		return fmt.Errorf("%d refused requests reached the transport", inner.calls)
	}
	e.add("requests that reached the transport", "0")
	return nil
}

func checkLoopback(r *runner, e *evidence) error {
	names := []string{"loopback-baseline", "loopback-delay-100ms"}
	outs := make([]*app.Outcome, len(names))
	errs := make([]error, len(names))
	done := make(chan int)
	for i, name := range names {
		go func() {
			outs[i], errs[i] = r.fresh(name)
			done <- i
		}()
	}
	for range names {
		<-done
	}
	if err := errors.Join(errs...); err != nil {
		return err
	}
	base, cand := outs[0], outs[1]
	e.add("injected", "%s added to every %s REST response; tolerance %s; real TLS sockets on 127.0.0.1", injectedDelay, delayedBroker, LoopbackTolerance)
	// Only the median is asserted: with a few dozen real-time samples the
	// tail quantiles are not stable enough to test.
	if err := checkShift(e, base.Summary, cand.Summary, []string{"rest-full"}, []float64{0.50}, LoopbackTolerance, false); err != nil {
		return err
	}
	for _, out := range outs {
		if err := auditBudgets(e, out); err != nil {
			return err
		}
	}
	for _, b := range cand.Summary.Metadata.Brokers {
		rb, err := restBroker(cand.Summary, "rest-full", b.Broker)
		if err != nil {
			return err
		}
		if rb.Coverage.OK != rb.Coverage.ScheduledMeasured {
			return fmt.Errorf("%s: %d of %d slots succeeded: %v", b.Broker, rb.Coverage.OK, rb.Coverage.ScheduledMeasured, rb.StatusCounts)
		}
		dns := rb.Metric(domain.MetricDNS)
		if !unknownMetric(dns) {
			return fmt.Errorf("%s: the host is an IP literal, so no DNS time can have been measured", b.Broker)
		}
		// The reused connection was opened during warm-up, so the measured
		// window must report no handshake at all rather than zeros.
		if !unknownMetric(rb.Metric(domain.MetricConnect)) || !unknownMetric(rb.Metric(domain.MetricTLS)) {
			return fmt.Errorf("%s: a reused connection reported handshake times", b.Broker)
		}
		ttfb, rtt := rb.Metric(domain.MetricTTFB), rb.Metric(domain.MetricRTT)
		if ttfb == nil || ttfb.Count != rtt.Count || *ttfb.P50.ValueNs > *rtt.P50.ValueNs {
			return fmt.Errorf("%s: time to first byte must be measured for every request and not exceed the round trip", b.Broker)
		}
		// The fresh-connection plan performs a TCP and a TLS handshake for
		// every request, and both must be measured every time.
		fb, err := restBroker(cand.Summary, "rest-ltp", b.Broker)
		if err != nil {
			return err
		}
		conn, tls, frtt := fb.Metric(domain.MetricConnect), fb.Metric(domain.MetricTLS), fb.Metric(domain.MetricRTT)
		if fb.Coverage.OK != fb.Coverage.ScheduledMeasured || conn.Count != fb.Coverage.OK || tls.Count != fb.Coverage.OK ||
			*conn.MinNs <= 0 || *tls.MinNs <= 0 || *conn.P50.ValueNs+*tls.P50.ValueNs > *frtt.P50.ValueNs {
			return fmt.Errorf("%s: fresh connections must report a connect and a TLS time for each of the %d requests", b.Broker, fb.Coverage.OK)
		}
		e.add("phases "+string(b.Broker), "reused connection: ttfb p50 %s of rtt p50 %s, connect and tls n/a; fresh connections (n=%d): connect p50 %s, tls p50 %s, rtt p50 %s; dns n/a (IP literal)",
			report.FormatNs(*ttfb.P50.ValueNs), report.FormatNs(*rtt.P50.ValueNs), conn.Count,
			report.FormatNs(*conn.P50.ValueNs), report.FormatNs(*tls.P50.ValueNs), report.FormatNs(*frtt.P50.ValueNs))

		sb, err := streamBroker(cand.Summary, "ws-ticks", b.Broker)
		if err != nil {
			return err
		}
		age := sb.Metric(domain.MetricTickAge)
		if sb.Ticks < 10 || age == nil || age.Count != sb.Ticks || *age.P50.ValueNs > time.Second.Nanoseconds() {
			return fmt.Errorf("%s: websocket stream delivered %d ticks", b.Broker, sb.Ticks)
		}
		e.add("stream "+string(b.Broker), "%d ticks over a real websocket, tick age p50 %s", sb.Ticks, report.FormatNs(*age.P50.ValueNs))
	}
	return nil
}
