package clock

import (
	"container/heap"
	"context"
	"sync"
	"time"
)

// Virtual is a deterministic simulated clock.
//
// Tasks started with Go run one at a time. A task runs until it calls Sleep;
// the clock then jumps to the earliest pending wake-up and resumes that task.
// Ties are broken by the order in which the sleeps were requested, so a run is
// reproducible regardless of how the Go scheduler interleaves goroutines, and
// shared state touched only by tasks needs no further synchronisation.
//
// Tasks must block only through this clock. A task that blocks on anything
// else stalls the simulation.
type Virtual struct {
	mu      sync.Mutex
	cond    *sync.Cond
	now     time.Time
	seq     uint64
	waiters waitHeap
	live    int  // tasks that have not returned
	active  bool // a task is currently running
	started bool // Wait has been called and tasks are being dispatched
}

type waiter struct {
	wake time.Time
	seq  uint64
	ch   chan struct{}
}

type waitHeap []*waiter

func (h waitHeap) Len() int { return len(h) }
func (h waitHeap) Less(i, j int) bool {
	if !h[i].wake.Equal(h[j].wake) {
		return h[i].wake.Before(h[j].wake)
	}
	return h[i].seq < h[j].seq
}
func (h waitHeap) Swap(i, j int) { h[i], h[j] = h[j], h[i] }
func (h *waitHeap) Push(x any)   { *h = append(*h, x.(*waiter)) }
func (h *waitHeap) Pop() any {
	old := *h
	n := len(old)
	w := old[n-1]
	old[n-1] = nil
	*h = old[:n-1]
	return w
}

// NewVirtual returns a virtual clock that starts at epoch.
func NewVirtual(epoch time.Time) *Virtual {
	v := &Virtual{now: epoch.UTC().Round(0)}
	v.cond = sync.NewCond(&v.mu)
	return v
}

// Now implements Clock.
func (v *Virtual) Now() time.Time {
	v.mu.Lock()
	defer v.mu.Unlock()
	return v.now
}

type virtualDeadlineKey struct{}

// WithTimeout implements Clock. The deadline is virtual: it is honoured by
// Sleep, not by the context's Done channel.
func (v *Virtual) WithTimeout(ctx context.Context, d time.Duration) (context.Context, context.CancelFunc) {
	dl := v.Now().Add(d)
	if prev, ok := VirtualDeadline(ctx); ok && prev.Before(dl) {
		dl = prev
	}
	ctx, cancel := context.WithCancel(ctx)
	return context.WithValue(ctx, virtualDeadlineKey{}, dl), cancel
}

// VirtualDeadline returns the virtual deadline carried by ctx, if any.
func VirtualDeadline(ctx context.Context) (time.Time, bool) {
	dl, ok := ctx.Value(virtualDeadlineKey{}).(time.Time)
	return dl, ok
}

// Sleep implements Clock. Outside a simulation (no Wait in progress) it simply
// advances the clock, which is convenient for single-goroutine tests.
func (v *Virtual) Sleep(ctx context.Context, d time.Duration) error {
	if d < 0 {
		d = 0
	}
	v.mu.Lock()
	if err := ctx.Err(); err != nil {
		v.mu.Unlock()
		return err
	}
	wake := v.now.Add(d)
	var err error
	if dl, ok := VirtualDeadline(ctx); ok && dl.Before(wake) {
		wake = dl
		if wake.Before(v.now) {
			wake = v.now
		}
		err = context.DeadlineExceeded
	}
	if !v.started {
		v.now = wake
		v.mu.Unlock()
		return err
	}
	w := v.pushLocked(wake)
	v.active = false
	v.dispatchLocked()
	v.mu.Unlock()
	<-w.ch
	return err
}

func (v *Virtual) pushLocked(wake time.Time) *waiter {
	v.seq++
	w := &waiter{wake: wake, seq: v.seq, ch: make(chan struct{})}
	heap.Push(&v.waiters, w)
	return w
}

// dispatchLocked resumes the next task if none is running.
func (v *Virtual) dispatchLocked() {
	if v.active || !v.started || v.waiters.Len() == 0 {
		return
	}
	w := heap.Pop(&v.waiters).(*waiter)
	if w.wake.After(v.now) {
		v.now = w.wake
	}
	v.active = true
	close(w.ch)
}

// Go implements Clock. The task does not start before Wait is called and, when
// started from inside another task, not before that task next sleeps.
func (v *Virtual) Go(fn func()) {
	v.mu.Lock()
	v.live++
	w := v.pushLocked(v.now)
	v.mu.Unlock()
	go func() {
		<-w.ch
		defer func() {
			v.mu.Lock()
			v.live--
			v.active = false
			if v.live == 0 {
				v.started = false
				v.cond.Broadcast()
			} else {
				v.dispatchLocked()
			}
			v.mu.Unlock()
		}()
		fn()
	}()
}

// Wait implements Clock: it runs the simulation until every task returned.
func (v *Virtual) Wait() {
	v.mu.Lock()
	defer v.mu.Unlock()
	if v.live == 0 {
		return
	}
	v.started = true
	v.dispatchLocked()
	for v.live > 0 {
		v.cond.Wait()
	}
}

// IsVirtual implements Clock.
func (*Virtual) IsVirtual() bool { return true }
