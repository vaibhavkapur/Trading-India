package gateway

import (
	"context"
	"errors"
	"net/http"
	"slices"
	"strings"
	"sync"
	"time"
	"trading-india/multi-broker-trading-gateway/adapter"
)

type Options struct {
	Mode    string
	Catalog Catalog
	// Remote contains only explicitly configured and entitled broker credentials.
	Remote    map[string]RemoteConfig
	Transport http.RoundTripper
	Clock     func() time.Time
}
type Service struct {
	mu        sync.Mutex
	mode      string
	catalog   Catalog
	now       func() time.Time
	journal   Journal
	adapters  map[string]Adapter
	receipts  receiptBook
	orders    map[string]Event
	confirmed map[string]Event
	commands  map[string]Event
	events    []Event
	changed   chan struct{}
	broken    bool
	ignored   int
}
type disabledAdapter struct{ cap Capability }

func (d disabledAdapter) Capabilities() Capability                      { return d.cap }
func (d disabledAdapter) Profile(context.Context) (Profile, error)      { return Profile{}, Unsupported }
func (d disabledAdapter) Status(context.Context, Order) (Report, error) { return Report{}, Unsupported }
func (d disabledAdapter) Write(context.Context, Command, Order) (BrokerAck, error) {
	return BrokerAck{}, Unsupported
}
func New(j Journal, o Options) (*Service, error) {
	if !modeValid(o.Mode) || o.Catalog.Version != 1 {
		return nil, Invalid
	}
	if o.Mode == "sandbox" && (len(o.Remote) != 1 || o.Remote["upstox"].Token == "" || o.Catalog.Source != "operator_verified_sandbox") {
		return nil, Denied
	}
	if o.Mode == "live_read_only" && len(o.Remote) == 0 {
		return nil, Denied
	}
	for b, c := range o.Remote {
		if !slices.Contains(brokers, b) || (o.Mode != "sandbox" && o.Mode != "live_read_only") || strings.TrimSpace(c.Token) == "" || strings.ContainsAny(c.Token+c.Key, " \r\n\t") || (b == "zerodha" && c.Key == "") {
			return nil, Denied
		}
	}
	if o.Clock == nil {
		o.Clock = func() time.Time { return time.Now().UTC() }
	}
	s := &Service{mode: o.Mode, catalog: o.Catalog, now: o.Clock, journal: j, orders: map[string]Event{}, confirmed: map[string]Event{}, commands: map[string]Event{}, receipts: receiptBook{}, adapters: map[string]Adapter{}, changed: make(chan struct{})}
	for _, b := range brokers {
		cap := Capability{Version: 1, Broker: b, Mode: o.Mode, AsOf: "2026-11-28", Profile: "unsupported", Orders: "unsupported", Status: "unsupported"}
		switch {
		case o.Mode == "fixture" || o.Mode == "paper":
			cap.Profile = "simulated"
			cap.Orders = "simulated"
			cap.Status = "simulated"
			s.adapters[b] = &fixtureAdapter{cap: cap, book: s.receipts, save: s.saveReceipt, now: o.Clock}
		case o.Remote[b].Token != "":
			if o.Mode == "sandbox" {
				cap.Orders = "sandbox"
			} else {
				cap.Profile = "remote"
			}
			s.adapters[b] = newRemote(cap, o.Remote[b], o.Transport)
		default:
			s.adapters[b] = disabledAdapter{cap}
		}
	}
	for _, a := range s.adapters {
		if e := adapter.CheckCapability(a.Capabilities()); e != nil {
			return nil, e
		}
	}
	if e := j.Replay(s.applyRecord); e != nil {
		return nil, e
	}
	return s, nil
}
func (s *Service) day() string {
	if s.mode == "fixture" || s.mode == "paper" {
		return FixtureDay
	}
	return s.now().In(ist).Format(time.DateOnly)
}
func (s *Service) applyRecord(r Record) error {
	if (r.Event == nil) == (r.Receipt == nil) {
		return Invalid
	}
	if r.Receipt != nil {
		p := r.Receipt
		e, ok := s.orders[p.OrderID]
		if (s.mode != "fixture" && s.mode != "paper") || !ok || e.Command.Client != r.ReceiptClient || e.Order.State != "UNKNOWN" || adapter.CheckReport(*p, e.Command.Intent.Qty) != nil {
			return Invalid
		}
		s.receipts[p.OrderID] = r
		return nil
	}
	e := *r.Event
	if !e.valid(s.mode, len(s.events)+1) || e.Order.ID != orderID(s.mode, e.Order.Intent.Account, e.Order.Intent.Client) {
		return Invalid
	}
	s.events = append(s.events, e)
	if e.Source == "dispatch_rejection" && e.Command.Action != "place" {
		prior, ok := s.confirmed[e.Order.ID]
		if !ok || prior.Order.Intent != e.Order.Intent {
			return Invalid
		}
		s.orders[e.Order.ID] = prior
	} else {
		s.orders[e.Order.ID] = e
		if e.Order.State != "UNKNOWN" {
			s.confirmed[e.Order.ID] = e
		}
	}
	s.commands[e.Command.Client] = e
	return nil
}
func (s *Service) persist(r Record) error {
	if s.broken {
		return Unavailable
	}
	if e := s.journal.Append(r); e != nil {
		s.broken = true
		return Unavailable
	}
	if e := s.applyRecord(r); e != nil {
		s.broken = true
		return Unavailable
	}
	close(s.changed)
	s.changed = make(chan struct{})
	return nil
}
func (s *Service) saveReceipt(client string, r Report) error {
	return s.persist(Record{Receipt: &r, ReceiptClient: client})
}
func (s *Service) record(c Command, o Order, source string, code Code) (Event, error) {
	e := Event{1, len(s.events) + 1, s.mode, source, s.day(), s.now().UTC(), c, o, code}
	if err := s.persist(Record{Event: &e}); err != nil {
		return Event{}, err
	}
	if code != "" {
		return e, code
	}
	return e, nil
}
func (s *Service) Capabilities() []Capability {
	out := make([]Capability, 0, len(brokers))
	for _, b := range brokers {
		out = append(out, s.adapters[b].Capabilities())
	}
	return out
}
func (s *Service) Profile(ctx context.Context, b string) (Profile, error) {
	a, ok := s.adapters[b]
	if !ok {
		return Profile{}, Invalid
	}
	p, e := a.Profile(ctx)
	if e != nil {
		return Profile{}, e
	}
	if e = adapter.CheckProfile(a.Capabilities(), p); e != nil {
		return Profile{}, e
	}
	return p, nil
}
func (s *Service) Get(id string) (Event, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	e, ok := s.orders[id]
	if !ok {
		return e, Missing
	}
	return e, nil
}
func replay(e Event) (Event, error) {
	if e.Error != "" {
		return e, e.Error
	}
	return e, nil
}
func (s *Service) Place(ctx context.Context, i Intent) (Event, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	id := orderID(s.mode, i.Account, i.Client)
	cmd := Command{Action: "place", Client: i.Client, Intent: i, OrderID: id}
	if e, ok := s.commands[i.Client]; ok {
		if e.Command != cmd {
			return Event{}, Conflict
		}
		return replay(e)
	}
	return s.dispatch(ctx, cmd, Order{ID: id, Intent: i})
}
func (s *Service) Change(ctx context.Context, id, action string, ch Change) (Event, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if ch.Version != 1 || !identifier.MatchString(ch.Client) || !slices.Contains([]string{"modify", "cancel"}, action) || (action == "cancel" && (ch.Qty != 0 || ch.Price != 0)) {
		return Event{}, Invalid
	}
	if e, ok := s.commands[ch.Client]; ok {
		c := e.Command
		if c.OrderID != id || c.Action != action || (action == "modify" && (ch.Qty != c.Intent.Qty || ch.Price != c.Intent.Price)) {
			return Event{}, Conflict
		}
		return replay(e)
	}
	e, ok := s.orders[id]
	if !ok {
		return Event{}, Missing
	}
	o := e.Order
	if o.State == "UNKNOWN" || o.State == "CANCEL_REQUESTED" || terminal(o.State) {
		return Event{}, Conflict
	}
	i := o.Intent
	if action == "modify" {
		i.Qty = ch.Qty
		i.Price = ch.Price
		if o.Filled != nil && i.Qty <= *o.Filled {
			return Event{}, Invalid
		}
	}
	return s.dispatch(ctx, Command{Action: action, Client: ch.Client, Intent: i, OrderID: id}, o)
}
func (s *Service) dispatch(ctx context.Context, c Command, previous Order) (Event, error) {
	if s.broken {
		return Event{}, Unavailable
	}
	if ctx.Err() != nil {
		return Event{}, Unavailable
	}
	a, ok := s.adapters[c.Intent.Broker]
	if !ok {
		return Event{}, Invalid
	}
	if a.Capabilities().Orders == "unsupported" {
		return Event{}, Unsupported
	}
	token, e := s.catalog.convert(c.Intent, s.day())
	if e != nil {
		return Event{}, e
	}
	if s.mode == "sandbox" && s.catalog.Observed.After(s.now()) {
		return Event{}, Stale
	}
	pending := previous
	pending.State = "UNKNOWN"
	pending.Token = token
	if _, e = s.record(c, pending, "intent_journal", Unknown); !errors.Is(e, Unknown) {
		return Event{}, e
	}
	ack, e := a.Write(ctx, c, pending)
	if ack.Ambiguous || errors.Is(e, Unknown) {
		return s.orders[c.OrderID], Unknown
	}
	if e != nil {
		if c.Action == "place" {
			previous.State = "REJECTED"
			previous.Token = token
		}
		outcome, err := s.record(c, previous, "dispatch_rejection", codeOf(e))
		if s.broken {
			return s.orders[c.OrderID], Unknown
		}
		return outcome, err
	}
	if adapter.CheckReport(ack.Report, c.Intent.Qty) != nil || ack.Report.OrderID != c.OrderID {
		return s.orders[c.OrderID], Unknown
	}
	result, err := s.accept(c, pending, ack.Report)
	if err != nil {
		return s.orders[c.OrderID], Unknown
	}
	return result, nil
}
func (s *Service) accept(c Command, o Order, r Report) (Event, error) {
	o.Intent = c.Intent
	o.State = r.State
	o.Observed = r.Observed.UTC()
	o.BrokerID = r.BrokerID
	if r.Filled != nil {
		filled := *r.Filled
		o.Filled = &filled
	}
	return s.record(c, o, fixedSource(s.mode), "")
}
func (s *Service) Reconcile(ctx context.Context, id string) (Event, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	e, ok := s.orders[id]
	if !ok {
		return Event{}, Missing
	}
	a := s.adapters[e.Order.Intent.Broker]
	if a.Capabilities().Status == "simulated" && s.receipts[id].ReceiptClient != e.Command.Client {
		return e, Unavailable
	}
	r, err := a.Status(ctx, e.Order)
	if err != nil {
		return e, err
	}
	return s.collect(e, r)
}
func (s *Service) collect(e Event, r Report) (Event, error) {
	o := e.Order
	if r.OrderID != o.ID || adapter.CheckReport(r, e.Command.Intent.Qty) != nil || (o.BrokerID != "" && r.BrokerID != o.BrokerID) {
		return e, Invalid
	}
	if terminal(o.State) || r.Observed.Before(o.Observed) || (o.Filled != nil && r.Filled != nil && *r.Filled < *o.Filled) ||
		(o.State == "PARTIAL" && (r.State == "ACCEPTED" || r.State == "REJECTED")) || (o.State == "CANCEL_REQUESTED" && r.State == "ACCEPTED") ||
		(o.State == r.State && (r.Filled == nil || (o.Filled != nil && *o.Filled == *r.Filled))) {
		s.ignored++
		return e, nil
	}
	return s.accept(e.Command, o, r)
}
func (s *Service) batch(after int) ([]Event, <-chan struct{}, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if after < 0 || after > len(s.events) {
		return nil, nil, Invalid
	}
	end := min(len(s.events), after+64)
	return slices.Clone(s.events[after:end]), s.changed, nil
}
func (s *Service) Health() map[string]any {
	s.mu.Lock()
	defer s.mu.Unlock()
	unknown := 0
	for _, e := range s.orders {
		if e.Order.State == "UNKNOWN" {
			unknown++
		}
	}
	var outbound uint64
	for _, a := range s.adapters {
		if v, ok := a.(*remoteAdapter); ok {
			outbound += v.transport.attempts.Load()
		}
	}
	return map[string]any{"version": 1, "mode": s.mode, "journal_healthy": !s.broken, "orders": len(s.orders), "unknown": unknown, "event_cursor": len(s.events), "ignored_updates": s.ignored, "provider_requests": outbound, "instrument_count": len(s.catalog.Instruments), "catalog_observed_at": s.catalog.Observed, "catalog_effective_until": s.catalog.Until, "catalog_current": s.day() >= s.catalog.From && s.day() <= s.catalog.Until}
}

// FixtureReport feeds a synthetic exchange update through the same reducer
// used by reconciliation. Only observations tied to a known receipt qualify.
func (s *Service) FixtureReport(r Report) (Event, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.mode != "fixture" && s.mode != "paper" {
		return Event{}, Unsupported
	}
	e, ok := s.orders[r.OrderID]
	if !ok {
		return Event{}, Missing
	}
	receipt := s.receipts[r.OrderID]
	if receipt.Receipt == nil || receipt.ReceiptClient != e.Command.Client || receipt.Receipt.BrokerID != r.BrokerID {
		return e, Conflict
	}
	return s.collect(e, r)
}
