// Package ratelimit enforces provider rate budgets on the sending side.
//
// A token bucket lets up to burst+rate*W requests through in a window W, which
// can exceed a provider's "N per W" rule. This limiter instead keeps a sliding
// log of grants and guarantees, for every budget (N, W), that any N+1
// consecutive grants span at least W. Equivalently: no half-open interval of
// length W ever contains more than N grants.
package ratelimit

import (
	"context"
	"fmt"
	"sort"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
)

// Budget allows at most Max grants in any interval of length Window.
type Budget struct {
	Max    int
	Window time.Duration
}

// BudgetStats reports how close the limiter came to a budget.
type BudgetStats struct {
	Budget Budget
	// MaxObserved is the largest number of grants seen in any window.
	MaxObserved int
}

// Limiter enforces several budgets at once. It is safe for concurrent use.
type Limiter struct {
	clk     clock.Clock
	budgets []Budget

	mu           sync.Mutex
	grants       []time.Time // ascending; pruned to the longest window
	blockedUntil time.Time
	maxObserved  []int
	total        int64
	longest      time.Duration
	maxN         int
}

// New returns a limiter for the given budgets.
func New(clk clock.Clock, budgets ...Budget) (*Limiter, error) {
	if len(budgets) == 0 {
		return nil, fmt.Errorf("ratelimit: at least one budget is required")
	}
	l := &Limiter{clk: clk, budgets: append([]Budget(nil), budgets...), maxObserved: make([]int, len(budgets))}
	for _, b := range budgets {
		if b.Max < 1 || b.Window <= 0 {
			return nil, fmt.Errorf("ratelimit: invalid budget %d per %s", b.Max, b.Window)
		}
		if b.Window > l.longest {
			l.longest = b.Window
		}
		if b.Max > l.maxN {
			l.maxN = b.Max
		}
	}
	return l, nil
}

// Wait reserves the earliest instant that satisfies every budget, blocks until
// then and returns it. Reservations are first come, first served. If ctx ends
// first the reservation is released and the context error is returned.
func (l *Limiter) Wait(ctx context.Context) (time.Time, error) {
	if err := ctx.Err(); err != nil {
		return time.Time{}, err
	}
	l.mu.Lock()
	now := l.clk.Now()
	at := l.earliestLocked(now)
	l.grants = append(l.grants, at)
	l.total++
	l.observeLocked(at)
	l.pruneLocked(now)
	l.mu.Unlock()

	if d := at.Sub(now); d > 0 {
		if err := l.clk.Sleep(ctx, d); err != nil {
			l.release(at)
			return time.Time{}, err
		}
	}
	return at, nil
}

// earliestLocked returns the smallest t >= now, not before any earlier
// reservation or block, at which one more grant keeps every budget satisfied.
func (l *Limiter) earliestLocked(now time.Time) time.Time {
	t := now
	if l.blockedUntil.After(t) {
		t = l.blockedUntil
	}
	n := len(l.grants)
	if n > 0 && l.grants[n-1].After(t) {
		t = l.grants[n-1]
	}
	// A grant at t is allowed for (Max, Window) when the Max-th most recent
	// grant is at or before t-Window. Each budget only ever pushes t later,
	// and a later t never violates a budget that was already satisfied.
	for _, b := range l.budgets {
		if n >= b.Max {
			if free := l.grants[n-b.Max].Add(b.Window); free.After(t) {
				t = free
			}
		}
	}
	return t
}

func (l *Limiter) observeLocked(at time.Time) {
	for i, b := range l.budgets {
		from := at.Add(-b.Window)
		// Grants in (at-Window, at].
		idx := sort.Search(len(l.grants), func(j int) bool { return l.grants[j].After(from) })
		if c := len(l.grants) - idx; c > l.maxObserved[i] {
			l.maxObserved[i] = c
		}
	}
}

// pruneLocked forgets grants that can no longer affect a decision. It prunes
// relative to the current time, not to the reservation just made: a
// reservation may still be released, and the grants it would have made
// irrelevant must then still be there.
func (l *Limiter) pruneLocked(now time.Time) {
	// Keep everything inside the longest window and at least maxN entries.
	cut := now.Add(-l.longest)
	idx := sort.Search(len(l.grants), func(j int) bool { return l.grants[j].After(cut) })
	if keep := len(l.grants) - l.maxN; idx > keep {
		idx = keep
	}
	if idx > 0 {
		l.grants = append(l.grants[:0], l.grants[idx:]...)
	}
}

// release drops an unused reservation when it is still the newest one.
// Otherwise it is left in place, which only makes the limiter stricter.
func (l *Limiter) release(at time.Time) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if n := len(l.grants); n > 0 && l.grants[n-1].Equal(at) {
		l.grants = l.grants[:n-1]
		l.total--
	}
}

// BlockUntil forbids grants before t, for example after a 429 with
// Retry-After. It never shortens an existing block.
func (l *Limiter) BlockUntil(t time.Time) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if t.After(l.blockedUntil) {
		l.blockedUntil = t
	}
}

// BlockedUntil returns the end of the current block (zero if none was set).
func (l *Limiter) BlockedUntil() time.Time {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.blockedUntil
}

// Total returns the number of grants issued.
func (l *Limiter) Total() int64 {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.total
}

// Stats returns the peak window occupancy per budget.
func (l *Limiter) Stats() []BudgetStats {
	l.mu.Lock()
	defer l.mu.Unlock()
	out := make([]BudgetStats, len(l.budgets))
	for i, b := range l.budgets {
		out[i] = BudgetStats{Budget: b, MaxObserved: l.maxObserved[i]}
	}
	return out
}

// MaxInWindow returns the largest number of timestamps that fall in any
// half-open interval (t-window, t]. It is the independent check used by tests
// and by the mock broker to audit a request log. times must be ascending.
func MaxInWindow(times []time.Time, window time.Duration) int {
	best, lo := 0, 0
	for hi := range times {
		for !times[lo].After(times[hi].Add(-window)) {
			lo++
		}
		if c := hi - lo + 1; c > best {
			best = c
		}
	}
	return best
}
