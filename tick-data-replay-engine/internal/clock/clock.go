// Package clock provides an injectable Clock abstraction supporting both
// deterministic virtual-time replay and wall-clock real-time replay.
package clock

import (
	"context"
	"sync"
	"time"
)

// Clock abstracts time progression for deterministic testing and speed-controlled replay.
type Clock interface {
	Now() time.Time
	Sleep(ctx context.Context, d time.Duration) error
	TotalSlept() time.Duration
	SleepCalls() uint64
}

// RealClock uses wall-clock time and real timers with context cancellation.
type RealClock struct {
	mu         sync.Mutex
	totalSlept time.Duration
	sleepCalls uint64
}

// NewRealClock constructs a wall-clock RealClock.
func NewRealClock() *RealClock { return &RealClock{} }

func (c *RealClock) Now() time.Time { return time.Now().UTC() }

func (c *RealClock) Sleep(ctx context.Context, d time.Duration) error {
	if d <= 0 {
		return ctx.Err()
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		c.mu.Lock()
		c.totalSlept += d
		c.sleepCalls++
		c.mu.Unlock()
		return nil
	}
}

func (c *RealClock) TotalSlept() time.Duration {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.totalSlept
}

func (c *RealClock) SleepCalls() uint64 {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.sleepCalls
}

// VirtualClock advances deterministically without wall-clock waiting.
type VirtualClock struct {
	mu         sync.Mutex
	current    time.Time
	totalSlept time.Duration
	sleepCalls uint64
}

// NewVirtualClock creates a deterministic VirtualClock initialized at start (UTC).
func NewVirtualClock(start time.Time) *VirtualClock {
	return &VirtualClock{current: start.UTC()}
}

func (c *VirtualClock) Now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.current
}

// Set jumps the virtual clock forward (or initializes it) to t.
func (c *VirtualClock) Set(t time.Time) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.current = t.UTC()
}

func (c *VirtualClock) Sleep(ctx context.Context, d time.Duration) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if d <= 0 {
		return nil
	}
	c.mu.Lock()
	c.current = c.current.Add(d)
	c.totalSlept += d
	c.sleepCalls++
	c.mu.Unlock()
	return nil
}

func (c *VirtualClock) TotalSlept() time.Duration {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.totalSlept
}

func (c *VirtualClock) SleepCalls() uint64 {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.sleepCalls
}
