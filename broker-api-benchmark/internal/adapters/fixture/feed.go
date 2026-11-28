package fixture

import (
	"context"
	"net/http"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
)

// feed is the pure, time-indexed description of a broker's tick stream. Tick
// k is generated at epoch + k*interval whether or not anyone is connected, so
// a reconnecting client sees a gap in sequence numbers. Both the simulated
// feed and the loopback websocket server are driven by it.
type feed struct {
	script StreamScript
	epoch  time.Time
	seed   uint64
	instID string
}

func (m *Mock) feed() feed {
	return feed{script: m.script.Stream, epoch: m.epoch, seed: streamSeed(m.seed, string(m.broker), "stream"), instID: m.inst.InstrumentID}
}

func (f feed) scripted() bool { return f.script.TickInterval > 0 }

// genOffset is when tick k is generated, as an offset from the epoch.
func (f feed) genOffset(k int64) time.Duration {
	return time.Duration(k) * f.script.TickInterval.D()
}

// firstTick is the first tick generated at or after the offset.
func (f feed) firstTick(offset time.Duration) int64 {
	iv := f.script.TickInterval.D()
	if offset <= 0 {
		return 0
	}
	return int64((offset + iv - 1) / iv)
}

// delay is the delivery delay of tick k. It depends only on the seed and k,
// so it is the same however often and in whatever order it is asked for.
func (f feed) delay(k int64) time.Duration {
	d := f.script.Delivery.Base.D()
	if j := f.script.Delivery.Jitter.D(); j > 0 {
		// splitmix64 of the tick index, mapped to [-1, 1).
		z := f.seed + uint64(k)*0x9e3779b97f4a7c15
		z = (z ^ (z >> 30)) * 0xbf58476d1ce4e5b9
		z = (z ^ (z >> 27)) * 0x94d049bb133111eb
		z ^= z >> 31
		u := float64(z>>11)/float64(1<<53)*2 - 1
		d += time.Duration(u * float64(j))
	}
	return d
}

// stalled reports whether a tick generated at the offset is withheld.
func (f feed) stalled(gen time.Duration) bool {
	for _, ft := range f.script.Faults {
		if ft.Kind == FaultStall && gen >= ft.At.D() && gen < ft.At.D()+ft.Duration.D() {
			return true
		}
	}
	return false
}

// rejectStatus is the HTTP status a handshake at the offset is refused with,
// or 0 when it is accepted.
func (f feed) rejectStatus(offset time.Duration) int {
	for _, ft := range f.script.Faults {
		if ft.Kind == FaultRejectHandshake && offset >= ft.At.D() && offset < ft.At.D()+ft.Duration.D() {
			return ft.Status
		}
	}
	return 0
}

// nextDrop is the first scripted drop strictly after the offset.
func (f feed) nextDrop(after time.Duration) (time.Duration, bool) {
	best, ok := time.Duration(0), false
	for _, ft := range f.script.Faults {
		if ft.Kind == FaultDrop && ft.At.D() > after && (!ok || ft.At.D() < best) {
			best, ok = ft.At.D(), true
		}
	}
	return best, ok
}

// wire renders tick k. The source timestamp is the generation time at
// millisecond resolution, or absent when the script omits it.
func (f feed) wire(k int64) probe.WireTick {
	seq := k
	w := probe.WireTick{Seq: &seq, InstrumentID: f.instID, LTPPaise: 123450 + 5*(k%40)}
	if !f.script.OmitSourceTs {
		ms := f.epoch.Add(f.genOffset(k)).UnixMilli()
		w.SourceTsUnixMs = &ms
	}
	return w
}

// SimFeed is the tick stream in virtual time.
type SimFeed struct {
	clk        clock.Clock
	f          feed
	authorized bool
}

// Connect implements probe.TickSource.
func (s *SimFeed) Connect(ctx context.Context) (probe.TickConn, error) {
	arrived := s.clk.Now().Sub(s.f.epoch)
	if err := s.clk.Sleep(ctx, s.f.script.Connect.D()); err != nil {
		return nil, err
	}
	if !s.authorized {
		return nil, &probe.HandshakeError{Status: http.StatusUnauthorized}
	}
	if st := s.f.rejectStatus(arrived); st != 0 {
		return nil, &probe.HandshakeError{Status: st}
	}
	connected := s.clk.Now().Sub(s.f.epoch)
	return &simConn{s: s, connected: connected, next: s.f.firstTick(connected)}, nil
}

type simConn struct {
	s         *SimFeed
	connected time.Duration
	next      int64
	closed    bool
}

func (c *simConn) sleepUntil(ctx context.Context, offset time.Duration) error {
	return c.s.clk.Sleep(ctx, c.s.f.epoch.Add(offset).Sub(c.s.clk.Now()))
}

// Next implements probe.TickConn.
func (c *simConn) Next(ctx context.Context) (probe.Tick, error) {
	if c.closed {
		return probe.Tick{}, probe.ErrStreamClosed
	}
	f := c.s.f
	for {
		k := c.next
		gen := f.genOffset(k)
		deliver := gen + f.delay(k)
		if d, ok := f.nextDrop(c.connected); ok && d <= deliver {
			if err := c.sleepUntil(ctx, d); err != nil {
				return probe.Tick{}, err
			}
			c.closed = true
			return probe.Tick{}, probe.ErrStreamClosed
		}
		if f.stalled(gen) {
			c.next++
			continue
		}
		if err := c.sleepUntil(ctx, deliver); err != nil {
			return probe.Tick{}, err
		}
		c.next++
		return f.wire(k).ToTick(), nil
	}
}

// Close implements probe.TickConn.
func (c *simConn) Close() error {
	c.closed = true
	return nil
}
