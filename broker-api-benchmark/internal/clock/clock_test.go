package clock

import (
	"context"
	"errors"
	"fmt"
	"reflect"
	"sync/atomic"
	"testing"
	"time"
)

var epoch = time.Date(2026, 11, 27, 4, 45, 0, 0, time.UTC)

func TestVirtualSleepAdvancesWithoutSimulation(t *testing.T) {
	v := NewVirtual(epoch)
	if err := v.Sleep(context.Background(), 3*time.Second); err != nil {
		t.Fatal(err)
	}
	if got := v.Now().Sub(epoch); got != 3*time.Second {
		t.Fatalf("advanced %s, want 3s", got)
	}
}

func TestVirtualDeadlineCutsSleepShort(t *testing.T) {
	v := NewVirtual(epoch)
	ctx, cancel := v.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	err := v.Sleep(ctx, 5*time.Second)
	if !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err = %v, want deadline exceeded", err)
	}
	if got := v.Now().Sub(epoch); got != 2*time.Second {
		t.Fatalf("advanced %s, want exactly the 2s deadline", got)
	}
	// A nested, later timeout must not extend the earlier deadline.
	ctx2, cancel2 := v.WithTimeout(ctx, time.Hour)
	defer cancel2()
	if dl, _ := VirtualDeadline(ctx2); !dl.Equal(epoch.Add(2 * time.Second)) {
		t.Fatalf("nested deadline %s was extended", dl)
	}
}

func TestVirtualSleepReturnsCanceledContext(t *testing.T) {
	v := NewVirtual(epoch)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if err := v.Sleep(ctx, time.Second); !errors.Is(err, context.Canceled) {
		t.Fatalf("err = %v, want canceled", err)
	}
	if !v.Now().Equal(epoch) {
		t.Fatal("clock advanced for a canceled sleep")
	}
}

// Tasks must interleave strictly by virtual time and be reproducible.
func TestVirtualSimulationIsDeterministic(t *testing.T) {
	run := func() []string {
		v := NewVirtual(epoch)
		var log []string // touched by one task at a time
		for _, task := range []struct {
			name   string
			period time.Duration
		}{{"a", 30 * time.Millisecond}, {"b", 20 * time.Millisecond}, {"c", 50 * time.Millisecond}} {
			v.Go(func() {
				for i := 0; i < 4; i++ {
					_ = v.Sleep(context.Background(), task.period)
					log = append(log, fmt.Sprintf("%s@%d", task.name, v.Now().Sub(epoch).Milliseconds()))
				}
			})
		}
		v.Wait()
		return log
	}
	want := []string{"b@20", "a@30", "b@40", "c@50", "a@60", "b@60", "b@80", "a@90", "c@100", "a@120", "c@150", "c@200"}
	for i := 0; i < 50; i++ {
		if got := run(); !reflect.DeepEqual(got, want) {
			t.Fatalf("run %d:\n got %v\nwant %v", i, got, want)
		}
	}
}

func TestVirtualOnlyOneTaskRunsAtATime(t *testing.T) {
	v := NewVirtual(epoch)
	var running, maxRunning atomic.Int32
	for i := 0; i < 8; i++ {
		v.Go(func() {
			for j := 0; j < 200; j++ {
				n := running.Add(1)
				for {
					m := maxRunning.Load()
					if n <= m || maxRunning.CompareAndSwap(m, n) {
						break
					}
				}
				running.Add(-1)
				_ = v.Sleep(context.Background(), time.Millisecond)
			}
		})
	}
	v.Wait()
	if got := maxRunning.Load(); got != 1 {
		t.Fatalf("%d tasks ran concurrently, want 1", got)
	}
}

func TestVirtualNestedGoAndReuse(t *testing.T) {
	v := NewVirtual(epoch)
	var order []string
	v.Go(func() {
		v.Go(func() { order = append(order, "child") })
		order = append(order, "parent")
		_ = v.Sleep(context.Background(), time.Second)
		order = append(order, "parent-after-sleep")
	})
	v.Wait()
	if want := []string{"parent", "child", "parent-after-sleep"}; !reflect.DeepEqual(order, want) {
		t.Fatalf("order %v, want %v", order, want)
	}
	// The clock is reusable for a second batch and keeps its time.
	v.Go(func() { _ = v.Sleep(context.Background(), time.Second) })
	v.Wait()
	if got := v.Now().Sub(epoch); got != 2*time.Second {
		t.Fatalf("time after second batch %s, want 2s", got)
	}
	v.Wait() // no tasks: must not block
}

func TestRealSleepHonoursContext(t *testing.T) {
	r := NewReal()
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Millisecond)
	defer cancel()
	start := time.Now()
	if err := r.Sleep(ctx, time.Minute); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err = %v", err)
	}
	if time.Since(start) > 5*time.Second {
		t.Fatal("sleep ignored the context")
	}
}

func TestMeasureQuality(t *testing.T) {
	q := MeasureQuality(10000)
	if q.GranularityNs <= 0 || q.GranularityNs > int64(time.Millisecond) {
		t.Fatalf("implausible granularity %dns", q.GranularityNs)
	}
}
