// Package clock provides the time source for the gate. Fixture mode never
// reads the wall clock for business decisions, which keeps demos, tests and
// reports reproducible and lets a weekend run exercise an open session.
package clock

import (
	"sync"
	"time"
)

// Clock is the only way gate code obtains the current time.
type Clock interface {
	Now() time.Time
}

// System is the wall clock, truncated to milliseconds.
type System struct{}

// Now implements Clock.
func (System) Now() time.Time { return time.Now().UTC().Truncate(time.Millisecond) }

// Fixture starts at a fixed instant. Frozen, it moves only when Advance is
// called; ticking, it also follows elapsed real time.
type Fixture struct {
	mu      sync.Mutex
	base    time.Time
	offset  time.Duration
	ticking bool
	started time.Time
}

// NewFixture returns a fixture clock starting at base.
func NewFixture(base time.Time, ticking bool) *Fixture {
	return &Fixture{base: base.UTC().Truncate(time.Millisecond), ticking: ticking, started: time.Now()}
}

// Now implements Clock.
func (f *Fixture) Now() time.Time {
	f.mu.Lock()
	defer f.mu.Unlock()
	t := f.base.Add(f.offset)
	if f.ticking {
		t = t.Add(time.Since(f.started))
	}
	return t.UTC().Truncate(time.Millisecond)
}

// Advance moves the clock forward. Negative durations are ignored: time in
// the gate never runs backwards.
func (f *Fixture) Advance(d time.Duration) {
	if d <= 0 {
		return
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.offset += d
}

// Offset is the total advance applied, including elapsed real time when ticking.
func (f *Fixture) Offset() time.Duration {
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.ticking {
		return f.offset + time.Since(f.started)
	}
	return f.offset
}

// SetOffset restores a persisted offset and restarts the ticking origin.
func (f *Fixture) SetOffset(d time.Duration) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if d < 0 {
		d = 0
	}
	f.offset = d
	f.started = time.Now()
}

// Ticking reports whether the clock follows real time.
func (f *Fixture) Ticking() bool { return f.ticking }
