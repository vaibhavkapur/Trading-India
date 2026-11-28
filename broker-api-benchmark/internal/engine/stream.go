package engine

import (
	"context"
	"errors"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/ratelimit"
)

// runStream keeps one tick stream open for the plan's window and measures
// freshness and recovery. Reconnects are controlled: every attempt takes a
// slot from the rate limiter and failed attempts back off exponentially, so a
// broken feed can never cause a reconnect storm.
func (r *run) runStream(plan domain.ProbePlan, src probe.TickSource, st *brokerState, lim *ratelimit.Limiter, out *StreamResult) {
	clk := r.e.Clock
	sp := plan.Stream
	start := r.epoch.Add(plan.Phase.D())
	warmEnd := start.Add(plan.Window.Warmup.D())
	end := warmEnd.Add(plan.Window.Duration.D())
	ns := func(t time.Time) int64 { return t.Sub(r.epoch).Nanoseconds() }

	if err := clk.Sleep(r.ctx, start.Sub(clk.Now())); err != nil {
		return
	}
	backoff := sp.BackoffInitial.D()
	open := -1 // index of the outage that has not recovered yet
	var lastTick *int64

	for clk.Now().Before(end) && r.ctx.Err() == nil {
		if halted, _ := st.isHalted(); halted {
			break
		}
		if _, err := lim.Wait(r.ctx); err != nil {
			break
		}
		if !clk.Now().Before(end) {
			break
		}

		cctx, cancel := clk.WithTimeout(r.ctx, plan.Timeout.D())
		t0 := clk.Now()
		conn, err := src.Connect(cctx)
		t1 := clk.Now()
		cancel()
		att := ConnectAttempt{StartNs: ns(t0), EndNs: ns(t1), Status: domain.StatusOK}
		if err != nil {
			att.Status, att.HTTPStatus = classifyConnectError(err)
		}
		out.Attempts = append(out.Attempts, att)
		r.obs.StreamConnect(out.Broker, plan.ID, att.Status)
		if open >= 0 {
			out.Outages[open].Attempts++
		}
		if st.record(att.Status) {
			_, reason := st.isHalted()
			r.log.Error("broker halted: failing closed", "broker", out.Broker, "plan", plan.ID, "reason", reason)
		}
		if err != nil {
			if att.Status == domain.StatusCanceled {
				break
			}
			r.log.Warn("stream connect failed", "broker", out.Broker, "plan", plan.ID, "status", att.Status, "backoff", backoff.String())
			if clk.Sleep(r.ctx, min(backoff, end.Sub(clk.Now()))) != nil {
				break
			}
			backoff = min(2*backoff, sp.BackoffMax.D())
			continue
		}
		backoff = sp.BackoffInitial.D()

		// Read until the window ends or the stream is lost.
		lost := false
		for !lost {
			remaining := end.Sub(clk.Now())
			if remaining <= 0 {
				break
			}
			rctx, cancel := clk.WithTimeout(r.ctx, min(sp.StaleAfter.D(), remaining))
			tick, err := conn.Next(rctx)
			cancel()
			now := clk.Now()
			if err != nil {
				if r.ctx.Err() != nil || !now.Before(end) {
					break // canceled, or the window ended while waiting
				}
				cause := CauseClosed
				if errors.Is(err, context.DeadlineExceeded) {
					cause = CauseStalled
				}
				// A connection that fails before delivering anything belongs
				// to the outage that is already open, not to a new one.
				if open < 0 {
					out.Outages = append(out.Outages, Outage{DetectedNs: ns(now), Cause: cause, LastTickNs: lastTick})
					open = len(out.Outages) - 1
					r.obs.Outage(out.Broker, plan.ID, cause)
				}
				r.log.Warn("stream lost", "broker", out.Broker, "plan", plan.ID, "cause", cause)
				lost = true
				break
			}
			recv := ns(now)
			obs := TickObs{Warmup: now.Before(warmEnd), RecvNs: recv, ObservedAtUnixNs: now.UnixNano(), Seq: tick.Seq}
			age := int64(0)
			if tick.SourceTs != nil {
				srcNs := tick.SourceTs.UnixNano()
				obs.SourceTsUnixNs = &srcNs
				age = obs.ObservedAtUnixNs - srcNs
			}
			out.Ticks = append(out.Ticks, obs)
			r.obs.Tick(out.Broker, plan.ID, tick.SourceTs != nil, age)
			if open >= 0 {
				out.Outages[open].RecoveredNs = &recv
				open = -1
			}
			lastTick = &recv
		}
		_ = conn.Close()
		if !lost {
			break
		}
	}
	out.Halted, out.HaltReason = st.isHalted()
}

// classifyConnectError maps a stream handshake failure to a probe status.
func classifyConnectError(err error) (domain.Status, *int) {
	var he *probe.HandshakeError
	switch {
	case errors.As(err, &he):
		code := he.Status
		return brokers.ClassifyHTTP(code), &code
	case errors.Is(err, context.DeadlineExceeded):
		return domain.StatusTimeout, nil
	case errors.Is(err, context.Canceled):
		return domain.StatusCanceled, nil
	}
	return domain.StatusNetworkError, nil
}
