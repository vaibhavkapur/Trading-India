package feed

import (
	"context"
	"slices"
	"strings"
	"time"

	"trading-india/market-data-aggregator/internal/market"
)

// Handle is the read-only projection of the gateway's bag.scoped_handle/v1.
type Handle struct {
	Version  string     `json:"schema_version"`
	ID       string     `json:"id"`
	Broker   string     `json:"broker"`
	Mode     string     `json:"mode"`
	Consumer string     `json:"consumer"`
	Scopes   []string   `json:"scopes"`
	Status   string     `json:"status"`
	Created  time.Time  `json:"created_at"`
	Expires  time.Time  `json:"expires_at"`
	Revoked  *time.Time `json:"revoked_at"`
}

func (h Handle) authorize(source string, at time.Time) error {
	validReference := h.Version == "bag.scoped_handle/v1" && strings.HasPrefix(h.ID, "hnd_") && len(h.ID) > 4
	correctAudience := h.Broker == source && h.Mode == "fixture" && h.Consumer == "market-data-aggregator"
	active := h.Status == "active" && h.Revoked == nil && !h.Created.IsZero() && !at.Before(h.Created) && at.Before(h.Expires)
	if !validReference || !correctAudience || !active || !slices.Equal(h.Scopes, []string{"marketdata.read"}) {
		return market.Permission
	}

	return nil
}

// Transport opens one isolated session and applies one atomic batch of desired subscriptions.
type Transport interface {
	Open(context.Context, string, Handle, time.Time) error
	Subscribe(context.Context, []market.Subscription) error
	Close()
}
type Mock struct {
	OfflineAttempts int
	opened          bool
	Source          string
	Batches         int
	Delivered       int
}

func (m *Mock) Open(ctx context.Context, source string, h Handle, at time.Time) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if err := h.authorize(source, at); err != nil {
		return err
	}
	if m.OfflineAttempts > 0 {
		m.OfflineAttempts--
		return market.Unavailable
	}
	m.Source = source
	m.opened = true
	return nil
}
func (m *Mock) Subscribe(ctx context.Context, subs []market.Subscription) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if !m.opened {
		return market.Unavailable
	}
	for _, sub := range subs {
		if sub.Source != m.Source {
			return market.Permission
		}
	}
	m.Batches++
	m.Delivered += len(subs)
	return nil
}
func (m *Mock) Close() { m.opened = false }

type Session struct {
	Source     string
	desired    []market.Subscription
	transport  Transport
	handle     Handle
	generation int
	connected  bool
	Attempts   int
}

func NewSession(source string, subs []market.Subscription, quota int, h Handle, t Transport) (*Session, error) {
	p, ok := market.Profiles[source]
	if !ok {
		return nil, market.Capability
	}
	if t == nil || quota < 1 || quota > p.MaxSubscriptions || len(subs) == 0 {
		return nil, market.Invalid
	}
	s := &Session{Source: source, handle: h, transport: t}
	seen := map[string]bool{}
	for _, sub := range subs {
		if sub.Key == "" || sub.Source != source || sub != market.NewSubscription(source, sub.Key, sub.Product) {
			return nil, market.Invalid
		}
		if sub.Product != p.Product {
			return nil, market.Capability
		}
		if !seen[sub.ID] {
			s.desired = append(s.desired, sub)
			seen[sub.ID] = true
		}
	}
	if len(s.desired) > quota {
		return nil, market.Quota
	}
	return s, nil
}
func (s *Session) Connect(ctx context.Context, generation int, at time.Time) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if err := s.handle.authorize(s.Source, at); err != nil {
		s.disconnect()
		return err
	}
	if generation <= 0 || generation < s.generation || (generation == s.generation && !s.connected) {
		return market.Stale
	}
	if generation == s.generation {
		return nil
	}
	s.disconnect()
	s.generation = generation
	for range 3 {
		if err := ctx.Err(); err != nil {
			return err
		}
		s.Attempts++
		attempt, cancel := context.WithTimeout(ctx, time.Second)
		err := s.transport.Open(attempt, s.Source, s.handle, at)
		if err == nil {
			err = s.transport.Subscribe(attempt, s.desired)
		}
		cancel()
		if err == nil {
			s.connected = true
			return nil
		}
		s.transport.Close()
		if err != market.Unavailable {
			return err
		}
	}
	return market.Unavailable
}
func (s *Session) disconnect() { s.connected = false; s.transport.Close() }
func (s *Session) Disconnect(generation int) bool {
	if s.connected && generation == s.generation {
		s.disconnect()
		return true
	}
	return false
}
func (s *Session) DesiredCount() int { return len(s.desired) }
func (s *Session) Check(generation int, at time.Time) error {
	if !s.connected || generation != s.generation {
		return market.Unavailable
	}
	if err := s.handle.authorize(s.Source, at); err != nil {
		s.disconnect()
		return err
	}
	return nil
}
func (s *Session) Allows(generation int, key string, at time.Time) error {
	if err := s.Check(generation, at); err != nil {
		return err
	}
	for _, sub := range s.desired {
		if sub.Key == key {
			return nil
		}
	}
	return market.Permission
}
func (s *Session) ActiveAt(at time.Time) bool { return s.Check(s.generation, at) == nil }
func (s *Session) Connected() bool            { return s.connected }
