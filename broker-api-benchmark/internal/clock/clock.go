// Package clock abstracts time so the same engine can run against real
// sockets in real time or against a simulated broker in virtual time.
package clock

import (
	"context"
	"sync"
	"time"
)

// Clock is the only source of time and of blocking used by the engine.
type Clock interface {
	// Now returns the current time. Differences between two readings are
	// monotonic: Real keeps Go's monotonic reading, Virtual never goes back.
	Now() time.Time
	// Sleep blocks for d, or until ctx is done or the deadline set by
	// WithTimeout passes, in which case it returns the context error.
	Sleep(ctx context.Context, d time.Duration) error
	// WithTimeout derives a context whose deadline is measured on this clock.
	WithTimeout(ctx context.Context, d time.Duration) (context.Context, context.CancelFunc)
	// Go starts fn as a task of this clock and Wait blocks until every task
	// has returned.
	Go(fn func())
	Wait()
	// IsVirtual reports whether time is simulated.
	IsVirtual() bool
}

// Real is the wall and monotonic clock of the Go runtime.
type Real struct{ wg sync.WaitGroup }

// NewReal returns a real clock.
func NewReal() *Real { return &Real{} }

// Now implements Clock. The monotonic reading is kept, so the result must not
// be passed through UTC(), In() or Round() before computing differences.
func (*Real) Now() time.Time { return time.Now() }

// Sleep implements Clock.
func (*Real) Sleep(ctx context.Context, d time.Duration) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if d <= 0 {
		return nil
	}
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// WithTimeout implements Clock.
func (*Real) WithTimeout(ctx context.Context, d time.Duration) (context.Context, context.CancelFunc) {
	return context.WithTimeout(ctx, d)
}

// Go implements Clock.
func (r *Real) Go(fn func()) { r.wg.Go(fn) }

// Wait implements Clock.
func (r *Real) Wait() { r.wg.Wait() }

// IsVirtual implements Clock.
func (*Real) IsVirtual() bool { return false }

// Quality is a measurement of the monotonic clock.
type Quality struct {
	// GranularityNs is the smallest non-zero step between two readings.
	GranularityNs int64
	// ReadOverheadNs is the mean cost of one reading.
	ReadOverheadNs int64
}

// MeasureQuality samples the real monotonic clock n times.
func MeasureQuality(n int) Quality {
	if n < 2 {
		n = 2
	}
	gran := int64(0)
	start := time.Now()
	prev := start
	for i := 0; i < n; i++ {
		now := time.Now()
		if d := now.Sub(prev).Nanoseconds(); d > 0 && (gran == 0 || d < gran) {
			gran = d
		}
		prev = now
	}
	return Quality{GranularityNs: gran, ReadOverheadNs: prev.Sub(start).Nanoseconds() / int64(n)}
}
