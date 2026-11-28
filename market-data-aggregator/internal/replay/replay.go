// Package replay drives the same bounded ingestion path for demo and load runs.
package replay

import (
	"context"
	"encoding/json"
	"fmt"
	"io/fs"
	"slices"
	"time"

	"trading-india/market-data-aggregator/fixtures"
	"trading-india/market-data-aggregator/internal/feed"
	"trading-india/market-data-aggregator/internal/market"
)

type Step struct {
	Op         string `json:"op"`
	MS         int64  `json:"ms"`
	Source     string `json:"source"`
	Generation int    `json:"generation"`
	Frame      string `json:"frame"`
}
type Config struct {
	Version       string                `json:"schema_version"`
	Mode          string                `json:"mode"`
	Synthetic     bool                  `json:"synthetic"`
	Start         time.Time             `json:"start"`
	Capacity      int                   `json:"queue_capacity"`
	FreshMS       int64                 `json:"fresh_ms"`
	RetentionMS   int64                 `json:"retention_ms"`
	Quota         int                   `json:"subscription_quota"`
	HandleIDs     map[string]string     `json:"handle_ids"`
	Subscriptions []market.Subscription `json:"subscriptions"`
	Steps         []Step                `json:"steps"`
}
type Bundle struct {
	Config   Config
	Registry market.Registry
	Issued   map[string]feed.Handle
	Frames   map[string][]byte
}

func Load() (Bundle, error) {
	var b Bundle
	b.Frames = map[string][]byte{}
	files, err := fs.ReadDir(fixtures.Files, "v1")
	if err != nil {
		return b, err
	}
	for _, f := range files {
		data, err := fixtures.Files.ReadFile("v1/" + f.Name())
		if err != nil {
			return b, err
		}
		switch f.Name() {
		case "gateway.json":
			err = json.Unmarshal(data, &b.Issued)
		case "registry.json":
			err = json.Unmarshal(data, &b.Registry)
		case "session.json":
			err = json.Unmarshal(data, &b.Config)
		default:
			b.Frames[f.Name()] = data
		}
		if err != nil {
			return b, market.Invalid
		}
	}
	return b, b.Registry.Validate()
}

type Connection struct {
	Connected     bool `json:"connected"`
	Attempts      int  `json:"open_attempts"`
	Batches       int  `json:"subscription_batches"`
	Subscriptions int  `json:"subscriptions_sent"`
	Expected      int  `json:"expected_instruments"`
	Covered       int  `json:"covered_instruments"`
}
type Result struct {
	Version     string                `json:"schema_version"`
	Mode        string                `json:"mode"`
	Synthetic   bool                  `json:"synthetic"`
	Health      string                `json:"health"`
	At          time.Time             `json:"as_of"`
	Connections map[string]Connection `json:"sources"`
	Metrics     map[string]*Counters  `json:"metrics"`
	QueuePeak   int                   `json:"queue_high_watermark"`
	Snapshots   map[string]Snapshot   `json:"snapshots"`
	Gaps        []market.Gap          `json:"recent_gaps"`
	Quarantine  []Diagnostic          `json:"recent_rejections"`
}
type Runner struct {
	bundle   Bundle
	monitor  *Monitor
	sessions map[string]*feed.Session
	mocks    map[string]*feed.Mock
	lastMS   int64
	ordinal  int
}

func New(b Bundle) (*Runner, error) {
	c := b.Config
	if c.Mode != "fixture" || !c.Synthetic {
		return nil, market.Permission
	}
	if c.Version != "mda.replay/v1" || c.Start.IsZero() || c.FreshMS <= 0 || c.RetentionMS > 86400000 || c.FreshMS >= c.RetentionMS || len(c.Subscriptions) == 0 {
		return nil, market.Invalid
	}
	if err := b.Registry.Validate(); err != nil {
		return nil, err
	}
	m, err := NewMonitor(c.Capacity, time.Duration(c.FreshMS)*time.Millisecond, time.Duration(c.RetentionMS)*time.Millisecond)
	if err != nil {
		return nil, err
	}
	r := &Runner{bundle: b, monitor: m, sessions: map[string]*feed.Session{}, mocks: map[string]*feed.Mock{}}
	grouped := map[string][]market.Subscription{}
	for _, s := range c.Subscriptions {
		grouped[s.Source] = append(grouped[s.Source], s)
	}
	for src, subs := range grouped {
		mock := &feed.Mock{}
		ref := c.HandleIDs[src]
		h := b.Issued[ref]
		if h.ID != ref {
			h = feed.Handle{}
		}
		s, err := feed.NewSession(src, subs, c.Quota, h, mock)
		if err != nil {
			return nil, err
		}
		r.sessions[src] = s
		r.mocks[src] = mock
	}
	return r, nil
}
func (r *Runner) Apply(ctx context.Context, st Step) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if st.MS < r.lastMS || st.MS > 86400000 {
		return market.Invalid
	}
	r.lastMS = st.MS
	r.ordinal++
	at := r.bundle.Config.Start.Add(time.Duration(st.MS) * time.Millisecond).UTC()
	if st.Op == "drain" {
		return r.monitor.drain(at)
	}
	r.monitor.expire(at)
	s := r.sessions[st.Source]
	if s == nil || st.Generation < 1 {
		return market.Invalid
	}
	id := market.ID("frame/v1", st.Source, fmt.Sprint(r.ordinal), at.Format(time.RFC3339Nano))
	switch st.Op {
	case "connect":
		if err := s.Connect(ctx, st.Generation, at); err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			r.monitor.Reject(st.Source, id, at, err)
		}
	case "disconnect":
		if s.Disconnect(st.Generation) {
			r.monitor.Gap(st.Source, "", "disconnect", id, at)
		}
	case "frame":
		raw, ok := r.bundle.Frames[st.Frame]
		if !ok {
			return market.Invalid
		}
		r.monitor.Counters[st.Source].Frames++
		err := r.ingest(s, st.Generation, at, raw)
		if err != nil {
			r.monitor.Reject(st.Source, id, at, err)
		}
	default:
		return market.Invalid
	}
	return nil
}
func (r *Runner) ingest(s *feed.Session, generation int, at time.Time, raw []byte) error {
	if err := s.Check(generation, at); err != nil {
		return err
	}
	quotes, err := feed.Decode(s.Source, raw)
	if err != nil {
		return err
	}
	// Validate the full message before publishing any of its instruments.
	batch := make([]market.Event, 0, len(quotes))
	for _, q := range quotes {
		if err := s.Allows(generation, q.Key, at); err != nil {
			return err
		}
		e, err := r.bundle.Registry.Normalize(s.Source, q, at, at)
		if err != nil {
			return err
		}
		batch = append(batch, e)
	}
	for _, e := range batch {
		r.monitor.enqueue(e)
	}
	return nil
}
func (r *Runner) Finish() (Result, error) {
	at := r.bundle.Config.Start.Add(time.Duration(r.lastMS) * time.Millisecond).UTC()
	if err := r.monitor.drain(at); err != nil {
		return Result{}, err
	}
	snapshots := r.monitor.snapshots(at)
	result := Result{Version: "mda.replay_result/v1", Mode: "fixture", Synthetic: true, Health: "healthy", At: at, Connections: map[string]Connection{}, Metrics: r.monitor.Counters, QueuePeak: r.monitor.Peak, Snapshots: snapshots, Gaps: r.monitor.Gaps, Quarantine: r.monitor.Quarantine}
	for src, s := range r.sessions {
		mock := r.mocks[src]
		c := Connection{Connected: s.ActiveAt(at), Attempts: s.Attempts, Batches: mock.Batches, Subscriptions: mock.Delivered, Expected: s.DesiredCount()}
		for _, snap := range snapshots {
			if snap.Event.Source == src {
				c.Covered++
				if snap.State != "fresh" {
					result.Health = "degraded"
				}
			}
		}
		result.Connections[src] = c
		m := r.monitor.Counters[src]
		if !c.Connected || c.Covered < c.Expected || m.Gaps > 0 || len(m.Errors) > 0 || m.Late > 0 || m.Expired > 0 {
			result.Health = "degraded"
		}
	}
	return result, nil
}
func Run(ctx context.Context, b Bundle) (Result, error) {
	return RunTo(ctx, b, nil)
}

// RunTo delivers each accepted snapshot update to a private sequential consumer.
func RunTo(ctx context.Context, b Bundle, consume func(market.Event) error) (Result, error) {
	r, err := New(b)
	if err != nil {
		return Result{}, err
	}
	r.monitor.consume = consume
	for _, st := range b.Config.Steps {
		if err = r.Apply(ctx, st); err != nil {
			return Result{}, err
		}
	}
	return r.Finish()
}
func SourceNames() []string {
	var names []string
	for src := range market.Profiles {
		names = append(names, src)
	}
	slices.Sort(names)
	return names
}
