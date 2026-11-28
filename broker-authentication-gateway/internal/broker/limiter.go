package broker

import (
	"context"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

// Default request ceiling per broker in the networked modes. It is a
// conservative gateway-wide cap, not a model of each broker's per-endpoint
// limits, which differ and are the consumer's responsibility.
const (
	DefaultRatePerSecond = 3.0
	DefaultBurst         = 5
)

// Limiter is a token bucket shared by everything that talks to one broker:
// the connector, the capability probes and consumer requests. A nil Limiter
// does not limit; offline modes use none.
type Limiter struct {
	mu     sync.Mutex
	rate   float64
	burst  float64
	tokens float64
	last   time.Time

	// Now and Sleep are replaceable for tests.
	Now   func() time.Time
	Sleep func(context.Context, time.Duration) error
}

// NewLimiter allows perSecond requests a second with the given burst.
func NewLimiter(perSecond float64, burst int) *Limiter {
	if perSecond <= 0 {
		perSecond = DefaultRatePerSecond
	}
	if burst < 1 {
		burst = 1
	}
	return &Limiter{rate: perSecond, burst: float64(burst), tokens: float64(burst), Now: time.Now, Sleep: sleepCtx}
}

// Wait blocks until a request may be sent or the context ends.
func (l *Limiter) Wait(ctx context.Context) error {
	if l == nil {
		return nil
	}
	for {
		l.mu.Lock()
		now := l.Now()
		// A clock that stepped backwards earns nothing and costs nothing.
		if !l.last.IsZero() && now.After(l.last) {
			l.tokens += now.Sub(l.last).Seconds() * l.rate
			if l.tokens > l.burst {
				l.tokens = l.burst
			}
		}
		l.last = now
		if l.tokens >= 1 {
			l.tokens--
			l.mu.Unlock()
			return nil
		}
		wait := time.Duration((1 - l.tokens) / l.rate * float64(time.Second))
		l.mu.Unlock()
		if err := l.Sleep(ctx, wait); err != nil {
			return contract.Errorf(contract.CodeSourceUnavailable, "request cancelled while waiting for the local rate limit").AsRetryable()
		}
	}
}
