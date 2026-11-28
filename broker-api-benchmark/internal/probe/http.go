package probe

import (
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// maxBody bounds how much of a response is read. A quote for one instrument is
// a few kilobytes; anything larger is treated as malformed.
const maxBody = 1 << 20

// HTTP probes one broker over HTTP.
type HTTP struct {
	Clock   clock.Clock
	Client  *http.Client
	Adapter brokers.Adapter
	BaseURL string
	Cred    brokers.Credential
	Inst    domain.InstrumentRef
	Epoch   time.Time
	RunID   string
}

// Result is a sample plus what the stream needs to react to it.
type Result struct {
	Sample     domain.Sample
	RetryAfter time.Duration
	BrokerCode string
}

// Probe sends one request and returns its sample. A probe is never retried:
// every attempt is its own sample, so failures stay visible in the error rate
// instead of being folded into latency.
//
// The returned error is non-nil only when the request could not be attempted
// at all (invalid input or a refusal by a safety boundary); such errors abort
// the run.
func (h *HTTP) Probe(ctx context.Context, plan domain.ProbePlan, slot int, intended time.Time, warmup bool) (Result, error) {
	ctx, cancel := h.Clock.WithTimeout(ctx, plan.Timeout.D())
	defer cancel()

	req, err := h.Adapter.BuildRequest(ctx, h.BaseURL, plan.Endpoint, h.Inst, h.Cred)
	if err != nil {
		return Result{}, err
	}
	tr := &tracer{clk: h.Clock}
	req = req.WithContext(httptrace.WithClientTrace(ctx, tr.hooks()))

	start := h.Clock.Now()
	resp, err := h.Client.Do(req)
	var body []byte
	if err == nil {
		body, err = io.ReadAll(io.LimitReader(resp.Body, maxBody+1))
		_ = resp.Body.Close()
	}
	end := h.Clock.Now()

	broker := h.Adapter.Profile().Broker
	s := domain.Sample{
		SchemaVersion:    domain.SchemaSample,
		RunID:            h.RunID,
		PlanID:           plan.ID,
		Broker:           broker,
		Operation:        plan.Endpoint,
		Slot:             slot,
		CorrelationID:    fmt.Sprintf("%s/%s/%s/%d", h.RunID, plan.ID, broker, slot),
		Warmup:           warmup,
		IntendedNs:       intended.Sub(h.Epoch).Nanoseconds(),
		StartNs:          start.Sub(h.Epoch).Nanoseconds(),
		EndNs:            end.Sub(h.Epoch).Nanoseconds(),
		ObservedAtUnixNs: end.UnixNano(),
		SourceTsKind:     domain.SourceTsNone,
		Phases:           tr.phases(start),
	}
	res := Result{}
	switch {
	case err != nil:
		// A domain error means a safety boundary refused the request (the
		// read-only guard or a request cap). That is not a measurement.
		if domain.CodeOf(err) != "" {
			return Result{}, err
		}
		s.Status = classifyTransportError(err)
		if resp != nil {
			s.HTTPStatus = &resp.StatusCode
		}
	case len(body) > maxBody:
		s.Status = domain.StatusMalformedResponse
		s.HTTPStatus = &resp.StatusCode
	default:
		s.HTTPStatus = &resp.StatusCode
		p := h.Adapter.Parse(plan.Endpoint, h.Inst, resp.StatusCode, resp.Header, body)
		s.Status = p.Status
		s.SourceTsInvalid = p.SourceTsInvalid
		if p.SourceTs != nil {
			ns := p.SourceTs.UnixNano()
			s.SourceTsUnixNs = &ns
			if ep, err := h.Adapter.Profile().Endpoint(plan.Endpoint); err == nil {
				s.SourceTsKind = ep.SourceTs
			}
		}
		res.RetryAfter, res.BrokerCode = p.RetryAfter, p.BrokerCode
	}
	res.Sample = s
	return res, nil
}

func classifyTransportError(err error) domain.Status {
	switch {
	case errors.Is(err, context.DeadlineExceeded):
		return domain.StatusTimeout
	case errors.Is(err, context.Canceled):
		return domain.StatusCanceled
	}
	var ne net.Error
	if errors.As(err, &ne) && ne.Timeout() {
		return domain.StatusTimeout
	}
	return domain.StatusNetworkError
}

// tracer collects httptrace events. Hooks may fire on other goroutines.
type tracer struct {
	clk clock.Clock
	mu  sync.Mutex

	dnsStart, dnsDone   time.Time
	connStart, connDone time.Time
	tlsStart, tlsDone   time.Time
	firstByte           time.Time
	reused              *bool
}

func (t *tracer) hooks() *httptrace.ClientTrace {
	set := func(dst *time.Time, onlyFirst bool) {
		now := t.clk.Now()
		t.mu.Lock()
		if !onlyFirst || dst.IsZero() {
			*dst = now
		}
		t.mu.Unlock()
	}
	return &httptrace.ClientTrace{
		DNSStart: func(httptrace.DNSStartInfo) { set(&t.dnsStart, true) },
		DNSDone: func(info httptrace.DNSDoneInfo) {
			if info.Err == nil {
				set(&t.dnsDone, true)
			}
		},
		// With dual-stack dialing several connects may race; the first start
		// and the first success describe the connection that was used.
		ConnectStart: func(string, string) { set(&t.connStart, true) },
		ConnectDone: func(_, _ string, err error) {
			if err == nil {
				set(&t.connDone, true)
			}
		},
		TLSHandshakeStart: func() { set(&t.tlsStart, true) },
		TLSHandshakeDone: func(_ tls.ConnectionState, err error) {
			if err == nil {
				set(&t.tlsDone, true)
			}
		},
		GotConn: func(info httptrace.GotConnInfo) {
			t.mu.Lock()
			r := info.Reused
			t.reused = &r
			t.mu.Unlock()
		},
		GotFirstResponseByte: func() { set(&t.firstByte, true) },
	}
}

// phases reports each phase that was observed from start to finish and leaves
// the others nil. A phase that did not happen is unknown, not zero.
func (t *tracer) phases(start time.Time) domain.Phases {
	t.mu.Lock()
	defer t.mu.Unlock()
	span := func(a, b time.Time) *int64 {
		if a.IsZero() || b.IsZero() {
			return nil
		}
		d := b.Sub(a).Nanoseconds()
		return &d
	}
	p := domain.Phases{
		DNSNs:      span(t.dnsStart, t.dnsDone),
		ConnectNs:  span(t.connStart, t.connDone),
		TLSNs:      span(t.tlsStart, t.tlsDone),
		ConnReused: t.reused,
	}
	if !t.firstByte.IsZero() {
		p.TTFBNs = span(start, t.firstByte)
	}
	return p
}
