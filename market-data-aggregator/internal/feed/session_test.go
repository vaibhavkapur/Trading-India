package feed

import (
	"context"
	"testing"
	"time"

	"trading-india/market-data-aggregator/internal/market"
)

func grant(at time.Time) Handle {
	return Handle{Version: "bag.scoped_handle/v1", ID: "hnd_fixture", Broker: "dhan", Mode: "fixture", Consumer: "market-data-aggregator", Scopes: []string{"marketdata.read"}, Status: "active", Created: at, Expires: at.Add(time.Hour)}
}
func TestSessionPermissions(t *testing.T) {
	at := time.Unix(1000, 0)
	for _, mutate := range []func(*Handle){
		func(h *Handle) { h.Mode = "live_read_only" }, func(h *Handle) { h.Version = "v0" }, func(h *Handle) { h.Scopes = []string{"orders.write"} }, func(h *Handle) { h.Scopes = nil },
		func(h *Handle) { h.ID = "" }, func(h *Handle) { h.Status = "revoked" }, func(h *Handle) { h.Revoked = &at }, func(h *Handle) { h.Created = at.Add(time.Second) },
		func(h *Handle) { h.Expires = at }, func(h *Handle) { h.Broker = "groww" }, func(h *Handle) { h.Consumer = "other" },
	} {
		h := grant(at)
		mutate(&h)
		m := &Mock{}
		s, err := NewSession("dhan", []market.Subscription{market.NewSubscription("dhan", "BSE:1", "ticker")}, 1, h, m)
		if err != nil {
			t.Fatal(err)
		}
		if err = s.Connect(t.Context(), 1, at); err != market.Permission || m.Batches != 0 || s.Connected() {
			t.Fatal(err, m)
		}
	}
}
func TestSessionLifecycle(t *testing.T) {
	at := time.Unix(1000, 0)
	h := grant(at)
	sub := market.NewSubscription("dhan", "BSE:1", "ticker")
	m := &Mock{OfflineAttempts: 2}
	s, err := NewSession("dhan", []market.Subscription{sub, sub}, 1, h, m)
	if err != nil {
		t.Fatal(err)
	}
	for _, gen := range []int{1, 1, 2, 2} {
		if err := s.Connect(t.Context(), gen, at); err != nil {
			t.Fatal(err)
		}
	}
	if m.Delivered != 2 || m.Batches != 2 || s.Attempts != 4 || s.Disconnect(1) {
		t.Fatal(m, s)
	}
	if s.Connect(t.Context(), 1, at) != market.Stale || s.Allows(1, sub.Key, at) != market.Unavailable || s.Allows(2, "BSE:2", at) != market.Permission {
		t.Fatal("stale session or unrequested instrument accepted")
	}
	if s.Allows(2, sub.Key, h.Expires) != market.Permission || s.Connected() {
		t.Fatal("expired handle accepted")
	}
	m.OfflineAttempts = 9
	if err = s.Connect(t.Context(), 3, at); err != market.Unavailable || s.Attempts != 7 {
		t.Fatal(err, s)
	}
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	if err = s.Connect(ctx, 4, at); err != context.Canceled || s.Attempts != 7 {
		t.Fatal(err, s)
	}
}
func TestSubscriptionPolicy(t *testing.T) {
	sub := market.NewSubscription("dhan", "BSE:1", "ticker")
	for _, c := range []struct {
		subs  []market.Subscription
		quota int
		want  error
	}{
		{[]market.Subscription{sub, market.NewSubscription("dhan", "BSE:2", "ticker")}, 1, market.Quota},
		{[]market.Subscription{market.NewSubscription("dhan", "BSE:1", "depth")}, 1, market.Capability},
		{[]market.Subscription{sub}, 101, market.Invalid},
		{[]market.Subscription{{Source: "dhan", Key: "BSE:1", Product: "ticker"}}, 1, market.Invalid},
	} {
		if _, err := NewSession("dhan", c.subs, c.quota, grant(time.Now()), &Mock{}); err != c.want {
			t.Fatal(err)
		}
	}
}
