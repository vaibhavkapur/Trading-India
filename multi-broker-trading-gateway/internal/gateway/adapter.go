package gateway

import (
	"context"
	"crypto/sha256"
	"fmt"
	"time"
	"trading-india/multi-broker-trading-gateway/adapter"
)

type Adapter = adapter.Adapter
type BrokerAck = adapter.BrokerAck

type receiptBook map[string]Record
type fixtureAdapter struct {
	cap       Capability
	book      receiptBook
	save      func(string, Report) error
	now       func() time.Time
	loseReply bool
	writes    int
}

func (a *fixtureAdapter) Capabilities() Capability { return a.cap }
func (a *fixtureAdapter) Profile(ctx context.Context) (Profile, error) {
	if e := ctx.Err(); e != nil {
		return Profile{}, e
	}
	yes := true
	return Profile{Version: 1, Broker: a.cap.Broker, Source: "synthetic", Observed: a.now(), Cash: &yes}, nil
}
func (a *fixtureAdapter) Write(ctx context.Context, c Command, o Order) (BrokerAck, error) {
	if e := ctx.Err(); e != nil {
		return BrokerAck{}, e
	}
	a.writes++
	state := "ACCEPTED"
	if c.Action == "cancel" {
		state = "CANCELLED"
	} else if o.Filled != nil && *o.Filled > 0 {
		state = "PARTIAL"
	}
	id := o.BrokerID
	if id == "" {
		id = "sim-" + o.ID
	}
	filled := o.Filled
	if filled == nil {
		zero := int64(0)
		filled = &zero
	}
	r := Report{Version: 1, OrderID: o.ID, BrokerID: id, State: state, Filled: filled, Observed: a.now()}
	if e := a.save(c.Client, r); e != nil {
		return BrokerAck{Ambiguous: true}, e
	}
	if a.loseReply {
		a.loseReply = false
		return BrokerAck{Ambiguous: true}, Unknown
	}
	return BrokerAck{Report: r}, nil
}
func (a *fixtureAdapter) Status(ctx context.Context, o Order) (Report, error) {
	if e := ctx.Err(); e != nil {
		return Report{}, e
	}
	r, ok := a.book[o.ID]
	if !ok {
		return Report{}, Unavailable
	}
	return *r.Receipt, nil
}
func orderID(mode, account, client string) string {
	h := sha256.Sum256([]byte(mode + "\x00" + account + "\x00" + client))
	return fmt.Sprintf("%x", h[:12])
}
