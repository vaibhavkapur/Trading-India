package engine

import (
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/ratelimit"
)

// maxBackoff caps the backoff applied after a rate-limit response that came
// without a Retry-After hint.
const maxBackoff = time.Minute

// Skip reasons reported to the observer.
const (
	SkipOverrun  = "overrun"
	SkipBackoff  = "backoff"
	SkipHalted   = "halted"
	SkipCanceled = "canceled"
)

// runREST probes one broker for one plan. The schedule is open loop: slot k
// is due at a fixed time whatever happened before it. Probes of one stream
// never overlap; a slot that cannot start within a quarter of the interval of
// its due time is skipped and counted rather than sent late, so a slow broker
// cannot make the run fall behind, burst, or be compared with observations
// the other brokers made at a different moment.
func (r *run) runREST(plan domain.ProbePlan, bi int, prober *probe.HTTP, st *brokerState, lim *ratelimit.Limiter, out *RESTResult) {
	clk := r.e.Clock
	interval := plan.Rate.Interval()
	maxLate := interval / 4
	slots := plan.Slots()
	cov := &out.Coverage
	backoff := time.Duration(0)

	skip := func(counter *int64, reason string) {
		*counter++
		r.obs.Skipped(out.Broker, plan.ID, reason)
	}

	for k := 0; k < slots; k++ {
		warm := time.Duration(k)*interval < plan.Window.Warmup.D()
		cov.Scheduled++
		if !warm {
			cov.ScheduledMeasured++
		}
		if r.ctx.Err() != nil {
			skip(&cov.SkippedCanceled, SkipCanceled)
			continue
		}
		if halted, _ := st.isHalted(); halted {
			skip(&cov.SkippedHalted, SkipHalted)
			continue
		}
		due := r.slotTime(plan, k, bi)
		now := clk.Now()
		if now.Sub(due) > maxLate {
			skip(&cov.SkippedOverrun, SkipOverrun)
			continue
		}
		if err := clk.Sleep(r.ctx, due.Sub(now)); err != nil {
			skip(&cov.SkippedCanceled, SkipCanceled)
			continue
		}
		// Another stream of this broker may have halted it meanwhile.
		if halted, _ := st.isHalted(); halted {
			skip(&cov.SkippedHalted, SkipHalted)
			continue
		}
		if lim.BlockedUntil().After(clk.Now()) {
			skip(&cov.SkippedBackoff, SkipBackoff)
			continue
		}
		if _, err := lim.Wait(r.ctx); err != nil {
			skip(&cov.SkippedCanceled, SkipCanceled)
			continue
		}

		res, err := prober.Probe(r.ctx, plan, k, due, warm)
		if err != nil {
			r.log.Error("probe aborted", "broker", out.Broker, "plan", plan.ID, "slot", k, "error", err)
			r.fail(err)
			return
		}
		s := res.Sample
		out.Samples = append(out.Samples, s)
		r.obs.Sample(s)
		cov.Sent++
		if !warm {
			cov.Measured++
			if s.Status == domain.StatusOK {
				cov.OK++
			}
		}

		if s.Status != domain.StatusOK {
			// Enough to explain a gap in the results, and nothing more: the
			// correlation ID names the run, plan, broker and slot only.
			r.log.Info("request failed", "correlation_id", s.CorrelationID, "broker", out.Broker, "plan", plan.ID, "slot", k,
				"status", s.Status, "broker_code", res.BrokerCode, "warmup", warm)
		}

		switch {
		case s.Status == domain.StatusOK:
			backoff = 0
		case s.Status == domain.StatusRateLimited:
			// Honour the server's hint; without one, back off exponentially.
			// The whole rate group pauses, because the budget is shared.
			pause := res.RetryAfter
			if pause <= 0 {
				backoff = min(max(2*backoff, interval), maxBackoff)
				pause = backoff
			}
			lim.BlockUntil(clk.Now().Add(pause))
			r.log.Warn("rate limited; backing off", "correlation_id", s.CorrelationID, "broker", out.Broker, "plan", plan.ID, "slot", k,
				"pause", pause.String(), "broker_code", res.BrokerCode)
		}
		if st.record(s.Status) {
			_, reason := st.isHalted()
			r.log.Error("broker halted: failing closed", "correlation_id", s.CorrelationID, "broker", out.Broker, "plan", plan.ID, "slot", k,
				"reason", reason, "broker_code", res.BrokerCode)
		}
	}
	out.Halted, out.HaltReason = st.isHalted()
}
