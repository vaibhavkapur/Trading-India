package replay

import (
	"slices"
	"time"

	"trading-india/market-data-aggregator/internal/market"
)

type Counters struct {
	Frames   int                 `json:"frames"`
	Accepted int                 `json:"enqueued"`
	Applied  int                 `json:"snapshots_applied"`
	Dropped  int                 `json:"dropped"`
	Late     int                 `json:"out_of_order"`
	Expired  int                 `json:"expired_queued"`
	Gaps     int                 `json:"gaps"`
	Errors   map[market.Code]int `json:"errors"`
}
type Diagnostic struct {
	ID     string      `json:"correlation_id"`
	Source string      `json:"source"`
	At     time.Time   `json:"at"`
	Code   market.Code `json:"code"`
}
type Snapshot struct {
	Event            market.Event `json:"event"`
	ReceiptAgeMS     int64        `json:"receipt_age_ms"`
	ObservationAgeMS *int64       `json:"observation_age_ms"`
	State            string       `json:"state"`
}
type Monitor struct {
	consume    func(market.Event) error
	capacity   int
	ttl, fresh time.Duration
	queue      []market.Event
	latest     map[string]market.Event
	Counters   map[string]*Counters
	Gaps       []market.Gap
	Quarantine []Diagnostic
	Peak       int
}

func NewMonitor(capacity int, fresh, ttl time.Duration) (*Monitor, error) {
	if capacity <= 0 || capacity > 65536 || fresh <= 0 || ttl <= fresh {
		return nil, market.Invalid
	}
	m := &Monitor{capacity: capacity, fresh: fresh, ttl: ttl, latest: map[string]market.Event{}, Counters: map[string]*Counters{}}
	for src := range market.Profiles {
		m.Counters[src] = &Counters{Errors: map[market.Code]int{}}
	}
	return m, nil
}
func (m *Monitor) Gap(src, instrument, reason, id string, at time.Time) {
	m.Counters[src].Gaps++
	g := market.Gap{Version: "mda.feed_gap/v1", ID: market.ID("gap", src, reason, id), Source: src, Instrument: instrument, At: at.UTC(), Reason: reason}
	if len(m.Gaps) == 32 {
		m.Gaps = slices.Delete(m.Gaps, 0, 1)
	}
	m.Gaps = append(m.Gaps, g)
}
func (m *Monitor) Reject(source, id string, at time.Time, err error) {
	code := market.ErrorCode(err)
	m.Counters[source].Errors[code]++
	if len(m.Quarantine) == 32 {
		m.Quarantine = slices.Delete(m.Quarantine, 0, 1)
	}
	m.Quarantine = append(m.Quarantine, Diagnostic{id, source, at.UTC(), code})
}
func (m *Monitor) enqueue(e market.Event) {
	c := m.Counters[e.Source]
	if len(m.queue) == m.capacity {
		c.Dropped++
		m.Gap(e.Source, e.Instrument, "queue_full", e.ID, e.Received)
		return
	}
	m.queue = append(m.queue, e)
	c.Accepted++
	m.Peak = max(m.Peak, len(m.queue))
}
func newer(e, p market.Event) bool {
	et, pt := e.OrderTime(e.Received), p.OrderTime(p.Received)
	if !et.Equal(pt) {
		return et.After(pt)
	}
	if !e.Received.Equal(p.Received) {
		return e.Received.After(p.Received)
	}
	return e.ID > p.ID
}
func (m *Monitor) expire(at time.Time) {
	cutoff := at.Add(-m.ttl)
	for k, e := range m.latest {
		if !e.Received.After(cutoff) {
			delete(m.latest, k)
		}
	}
	m.Gaps = slices.DeleteFunc(m.Gaps, func(g market.Gap) bool { return !g.At.After(cutoff) })
	m.Quarantine = slices.DeleteFunc(m.Quarantine, func(d Diagnostic) bool { return !d.At.After(cutoff) })
	// Replay enforces monotonic receive times, so expired events form a prefix.
	expired := 0
	for _, e := range m.queue {
		if e.Received.After(cutoff) {
			break
		}
		m.Counters[e.Source].Expired++
		expired++
	}
	m.queue = slices.Delete(m.queue, 0, expired)
}
func (m *Monitor) drain(at time.Time) error {
	m.expire(at)
	for i, e := range m.queue {
		k := e.Source + "/" + e.Instrument
		c := m.Counters[e.Source]
		if prior, ok := m.latest[k]; ok && !newer(e, prior) {
			c.Late++
			continue
		}
		if m.consume != nil {
			if err := m.consume(e); err != nil {
				m.queue = slices.Delete(m.queue, 0, i)
				return err
			}
		}
		m.latest[k] = e
		c.Applied++
	}
	clear(m.queue)
	m.queue = m.queue[:0]
	return nil
}
func (m *Monitor) snapshots(at time.Time) map[string]Snapshot {
	m.expire(at)
	out := map[string]Snapshot{}
	for k, e := range m.latest {
		age := at.Sub(e.Received)
		var observationAge *int64
		state := "unknown_observation_time"
		if observed := e.Observed(); observed != nil {
			lag := at.Sub(*observed)
			ms := lag.Milliseconds()
			observationAge = &ms
			switch {
			case lag < 0:
				state = "clock_skew"
			case lag > m.fresh:
				state = string(market.Stale)
			default:
				state = "fresh"
			}
		}
		if age > m.fresh {
			state = string(market.Stale)
		}
		out[k] = Snapshot{Event: e, ReceiptAgeMS: age.Milliseconds(), ObservationAgeMS: observationAge, State: state}
	}
	return out
}
