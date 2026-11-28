package ratelimit

import (
	"context"
	"errors"
	"math/rand/v2"
	"sort"
	"sync"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
)

var epoch = time.Date(2026, 11, 27, 4, 45, 0, 0, time.UTC)

// assertBudget checks the defining property directly: any Max+1 consecutive
// grants span at least Window.
func assertBudget(t *testing.T, grants []time.Time, b Budget) {
	t.Helper()
	for i := 0; i+b.Max < len(grants); i++ {
		if span := grants[i+b.Max].Sub(grants[i]); span < b.Window {
			t.Fatalf("budget %d per %s violated: grants %d..%d span only %s", b.Max, b.Window, i, i+b.Max, span)
		}
	}
	if got := MaxInWindow(grants, b.Window); got > b.Max {
		t.Fatalf("budget %d per %s violated: %d grants in one window", b.Max, b.Window, got)
	}
}

func TestSingleBudgetSpacesGrants(t *testing.T) {
	v := clock.NewVirtual(epoch)
	l, err := New(v, Budget{Max: 1, Window: time.Second})
	if err != nil {
		t.Fatal(err)
	}
	var grants []time.Time
	for i := 0; i < 5; i++ {
		at, err := l.Wait(context.Background())
		if err != nil {
			t.Fatal(err)
		}
		grants = append(grants, at)
	}
	for i, g := range grants {
		if want := epoch.Add(time.Duration(i) * time.Second); !g.Equal(want) {
			t.Fatalf("grant %d at %s, want %s", i, g, want)
		}
	}
	if !v.Now().Equal(grants[4]) {
		t.Fatal("Wait returned before its grant time")
	}
}

func TestBurstThenWindow(t *testing.T) {
	v := clock.NewVirtual(epoch)
	l, _ := New(v, Budget{Max: 3, Window: time.Second})
	var offsets []time.Duration
	for i := 0; i < 7; i++ {
		at, _ := l.Wait(context.Background())
		offsets = append(offsets, at.Sub(epoch))
	}
	want := []time.Duration{0, 0, 0, time.Second, time.Second, time.Second, 2 * time.Second}
	for i := range want {
		if offsets[i] != want[i] {
			t.Fatalf("offsets %v, want %v", offsets, want)
		}
	}
}

// The Upstox-style triple budget must hold in every window simultaneously,
// under randomly timed demand.
func TestMultipleBudgetsHoldUnderRandomDemand(t *testing.T) {
	budgets := []Budget{{Max: 5, Window: time.Second}, {Max: 20, Window: 10 * time.Second}, {Max: 60, Window: time.Minute}}
	rng := rand.New(rand.NewPCG(1, 2))
	for trial := 0; trial < 20; trial++ {
		v := clock.NewVirtual(epoch)
		l, _ := New(v, budgets...)
		var grants []time.Time
		for i := 0; i < 400; i++ {
			// Idle gaps from 0 to 800ms, with occasional long pauses.
			gap := time.Duration(rng.IntN(800)) * time.Millisecond
			if rng.IntN(25) == 0 {
				gap = time.Duration(rng.IntN(90)) * time.Second
			}
			_ = v.Sleep(context.Background(), gap)
			at, err := l.Wait(context.Background())
			if err != nil {
				t.Fatal(err)
			}
			grants = append(grants, at)
		}
		for _, b := range budgets {
			assertBudget(t, grants, b)
		}
		for i, s := range l.Stats() {
			if s.MaxObserved > budgets[i].Max {
				t.Fatalf("stats report %d > budget %d", s.MaxObserved, budgets[i].Max)
			}
			if got := MaxInWindow(grants, budgets[i].Window); got != s.MaxObserved {
				t.Fatalf("stats MaxObserved %d disagrees with audit %d", s.MaxObserved, got)
			}
		}
	}
}

// Concurrent tasks sharing one limiter must still respect the budget.
func TestConcurrentTasksShareBudget(t *testing.T) {
	v := clock.NewVirtual(epoch)
	b := Budget{Max: 2, Window: time.Second}
	l, _ := New(v, b)
	var grants []time.Time
	for task := 0; task < 4; task++ {
		v.Go(func() {
			for i := 0; i < 25; i++ {
				at, err := l.Wait(context.Background())
				if err != nil {
					t.Error(err)
					return
				}
				grants = append(grants, at)
				_ = v.Sleep(context.Background(), 100*time.Millisecond)
			}
		})
	}
	v.Wait()
	sort.Slice(grants, func(i, j int) bool { return grants[i].Before(grants[j]) })
	if len(grants) != 100 {
		t.Fatalf("%d grants, want 100", len(grants))
	}
	assertBudget(t, grants, b)
}

func TestRealClockConcurrentWaiters(t *testing.T) {
	b := Budget{Max: 5, Window: 50 * time.Millisecond}
	l, _ := New(clock.NewReal(), b)
	var mu sync.Mutex
	var grants []time.Time
	var wg sync.WaitGroup
	for g := 0; g < 8; g++ {
		wg.Go(func() {
			for i := 0; i < 5; i++ {
				at, err := l.Wait(context.Background())
				if err != nil {
					t.Error(err)
					return
				}
				mu.Lock()
				grants = append(grants, at)
				mu.Unlock()
			}
		})
	}
	wg.Wait()
	sort.Slice(grants, func(i, j int) bool { return grants[i].Before(grants[j]) })
	assertBudget(t, grants, b)
}

func TestBlockUntilDelaysGrants(t *testing.T) {
	v := clock.NewVirtual(epoch)
	l, _ := New(v, Budget{Max: 10, Window: time.Second})
	l.BlockUntil(epoch.Add(30 * time.Second))
	l.BlockUntil(epoch.Add(5 * time.Second)) // must not shorten the block
	at, _ := l.Wait(context.Background())
	if want := epoch.Add(30 * time.Second); !at.Equal(want) {
		t.Fatalf("grant at %s, want %s", at, want)
	}
}

func TestCanceledWaitReleasesReservation(t *testing.T) {
	v := clock.NewVirtual(epoch)
	l, _ := New(v, Budget{Max: 1, Window: time.Second})
	if _, err := l.Wait(context.Background()); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := v.WithTimeout(context.Background(), 100*time.Millisecond)
	defer cancel()
	if _, err := l.Wait(ctx); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err = %v, want deadline exceeded", err)
	}
	if l.Total() != 1 {
		t.Fatalf("total %d, want 1 after the reservation was released", l.Total())
	}
	// The released slot is available again at epoch+1s, not epoch+2s.
	at, _ := l.Wait(context.Background())
	if want := epoch.Add(time.Second); !at.Equal(want) {
		t.Fatalf("grant at %s, want %s", at, want)
	}
}

func TestNewRejectsInvalidBudgets(t *testing.T) {
	v := clock.NewVirtual(epoch)
	for _, bs := range [][]Budget{nil, {{Max: 0, Window: time.Second}}, {{Max: 1, Window: 0}}} {
		if _, err := New(v, bs...); err == nil {
			t.Fatalf("budgets %v accepted", bs)
		}
	}
}

func TestMaxInWindowIsHalfOpen(t *testing.T) {
	at := func(ms int) time.Time { return epoch.Add(time.Duration(ms) * time.Millisecond) }
	// Two requests exactly one window apart are in different windows.
	if got := MaxInWindow([]time.Time{at(0), at(1000)}, time.Second); got != 1 {
		t.Fatalf("got %d, want 1", got)
	}
	if got := MaxInWindow([]time.Time{at(0), at(999), at(1500)}, time.Second); got != 2 {
		t.Fatalf("got %d, want 2", got)
	}
	if got := MaxInWindow(nil, time.Second); got != 0 {
		t.Fatalf("got %d, want 0", got)
	}
}
