package gateway

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const sandboxHost = "api-sandbox.upstox.com"

var profiles = map[string]string{
	"zerodha": "https://api.kite.trade/user/profile",
	"groww":   "https://api.groww.in/v1/user/detail",
	"upstox":  "https://api.upstox.com/v2/user/profile",
	"dhan":    "https://api.dhan.co/v2/profile",
}

type RemoteConfig struct {
	Token string
	Key   string
}

// Only the adapter can construct requests. Check mode, method and exact target
// again immediately before handing any credentials to the HTTP transport.
type guardedTransport struct {
	base         http.RoundTripper
	mode, broker string
	attempts     atomic.Uint64
}

func (t *guardedTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	allowed := t.mode == "live_read_only" && r.Method == "GET" && r.URL.String() == profiles[t.broker]
	if t.mode == "sandbox" && t.broker == "upstox" && r.URL.Scheme == "https" && r.URL.Host == sandboxHost && r.URL.User == nil && r.URL.RawPath == "" {
		switch r.URL.Path {
		case "/v2/order/place":
			allowed = r.Method == "POST" && r.URL.RawQuery == ""
		case "/v2/order/modify":
			allowed = r.Method == "PUT" && r.URL.RawQuery == ""
		case "/v2/order/cancel":
			allowed = r.Method == "DELETE" && identifier.MatchString(r.URL.Query().Get("order_id")) && r.URL.RawQuery == "order_id="+r.URL.Query().Get("order_id")
		}
	}
	if !allowed {
		return nil, Denied
	}
	t.attempts.Add(1)
	return t.base.RoundTrip(r)
}

type remoteAdapter struct {
	cap             Capability
	cfg             RemoteConfig
	client          *http.Client
	transport       *guardedTransport
	mu              sync.Mutex
	next, openUntil time.Time
	failures        int
}

func newRemote(cap Capability, cfg RemoteConfig, base http.RoundTripper) *remoteAdapter {
	if base == nil {
		base = &http.Transport{DisableKeepAlives: true, TLSHandshakeTimeout: 3 * time.Second, ResponseHeaderTimeout: 4 * time.Second}
	}
	t := &guardedTransport{mode: cap.Mode, broker: cap.Broker, base: base}
	return &remoteAdapter{cap: cap, cfg: cfg, transport: t, client: &http.Client{Transport: t, Timeout: 5 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}
}
func (a *remoteAdapter) Capabilities() Capability { return a.cap }
func (a *remoteAdapter) admit() error {
	a.mu.Lock()
	defer a.mu.Unlock()
	now := time.Now()
	if now.Before(a.openUntil) {
		return OpenCircuit
	}
	if now.Before(a.next) {
		return Limited
	}
	a.next = now.Add(time.Second)
	return nil
}
func (a *remoteAdapter) observe(err error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if errors.Is(err, Unavailable) || errors.Is(err, Unknown) {
		a.failures++
		if a.failures >= 3 {
			a.openUntil = time.Now().Add(30 * time.Second)
		}
		return
	}
	a.failures = 0
}
func (a *remoteAdapter) call(ctx context.Context, method, target string, body any) ([]byte, error) {
	if e := a.admit(); e != nil {
		return nil, e
	}
	var payload []byte
	if body != nil {
		var e error
		payload, e = json.Marshal(body)
		if e != nil {
			return nil, Invalid
		}
	}
	req, e := http.NewRequestWithContext(ctx, method, target, bytes.NewReader(payload))
	if e != nil {
		return nil, Invalid
	}
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	switch a.cap.Broker {
	case "zerodha":
		req.Header.Set("Authorization", "token "+a.cfg.Key+":"+a.cfg.Token)
		req.Header.Set("X-Kite-Version", "3")
	case "dhan":
		req.Header.Set("access-token", a.cfg.Token)
	default:
		req.Header.Set("Authorization", "Bearer "+a.cfg.Token)
		if a.cap.Broker == "groww" {
			req.Header.Set("X-API-VERSION", "1.0")
		}
	}
	resp, e := a.client.Do(req)
	uncertain := Unavailable
	if method != "GET" {
		uncertain = Unknown
	}
	if e != nil {
		a.observe(uncertain)
		return nil, uncertain
	}
	defer resp.Body.Close()
	switch resp.StatusCode {
	case 401, 403:
		return nil, Denied
	case 429:
		a.mu.Lock()
		a.next = time.Now().Add(30 * time.Minute)
		a.mu.Unlock()
		return nil, Limited
	}
	b, e := io.ReadAll(io.LimitReader(resp.Body, 65537))
	if e != nil || len(b) > 65536 || resp.StatusCode != 200 {
		// Only a structured validation rejection is a definite failed write.
		var rej struct {
			Status string
			Errors []json.RawMessage
		}
		if method != "GET" && resp.StatusCode == 400 && json.Unmarshal(b, &rej) == nil && rej.Status == "error" && len(rej.Errors) > 0 {
			return nil, Invalid
		}
		a.observe(uncertain)
		return nil, uncertain
	}
	return b, nil
}
func (a *remoteAdapter) Profile(ctx context.Context) (Profile, error) {
	if a.cap.Profile != "remote" {
		return Profile{}, Unsupported
	}
	for attempt := 0; attempt < 2; attempt++ {
		b, e := a.call(ctx, "GET", profiles[a.cap.Broker], nil)
		if e == nil {
			p, e := parseProfile(a.cap.Broker, b)
			a.observe(e)
			return p, e
		}
		if attempt == 1 || !errors.Is(e, Unavailable) {
			return Profile{}, e
		}
		select {
		case <-ctx.Done():
			return Profile{}, Unavailable
		case <-time.After(time.Second):
		}
	}
	return Profile{}, Unavailable
}
func parseProfile(broker string, b []byte) (Profile, error) {
	var raw struct {
		Status string
		Data   *struct {
			Exchanges []string `json:"exchanges"`
		}
		Payload *struct {
			Segments []string `json:"active_segments"`
		}
		Segments *string `json:"activeSegment"`
		ClientID string  `json:"dhanClientId"`
	}
	if json.Unmarshal(b, &raw) != nil {
		return Profile{}, Unavailable
	}
	p := Profile{Version: 1, Broker: broker, Source: "broker_profile", Observed: time.Now().UTC()}
	switch broker {
	case "dhan":
		if raw.ClientID == "" {
			return p, Unavailable
		}
		if raw.Segments != nil {
			p.Cash = normalizedCash(strings.Split(*raw.Segments, ","), "EQUITY")
		}
	case "groww":
		if raw.Status != "SUCCESS" || raw.Payload == nil {
			return p, Unavailable
		}
		p.Cash = normalizedCash(raw.Payload.Segments, "CASH")
	default:
		if raw.Status != "success" || raw.Data == nil {
			return p, Unavailable
		}
		p.Cash = normalizedCash(raw.Data.Exchanges, "NSE", "BSE", "NSE_EQ", "BSE_EQ")
	}
	return p, nil
}
func (a *remoteAdapter) Status(context.Context, Order) (Report, error) { return Report{}, Unsupported }
func (a *remoteAdapter) Write(ctx context.Context, c Command, o Order) (BrokerAck, error) {
	if a.cap.Orders != "sandbox" || !slices.Contains([]string{"place", "modify", "cancel"}, c.Action) {
		return BrokerAck{}, Unsupported
	}
	i := c.Intent
	target := "https://" + sandboxHost + "/v2/order/" + c.Action
	method := "POST"
	state := "ACCEPTED"
	var payload any
	fields := map[string]any{"quantity": i.Qty, "price": exactINR(i.Price), "order_type": "LIMIT", "validity": "DAY", "disclosed_quantity": 0, "trigger_price": 0}
	switch c.Action {
	case "place":
		fields["instrument_token"] = o.Token
		fields["product"] = "D"
		fields["transaction_type"] = i.Side
		fields["is_amo"] = false
		fields["tag"] = o.ID
		payload = fields
	case "modify":
		method = "PUT"
		fields["order_id"] = o.BrokerID
		payload = fields
	case "cancel":
		method = "DELETE"
		target += "?order_id=" + url.QueryEscape(o.BrokerID)
		state = "CANCEL_REQUESTED"
	}
	b, e := a.call(ctx, method, target, payload)
	if e != nil {
		return BrokerAck{Ambiguous: e == Unknown}, e
	}
	var v struct {
		Status string
		Data   struct {
			ID string `json:"order_id"`
		}
	}
	if json.Unmarshal(b, &v) != nil || v.Status != "success" || !identifier.MatchString(v.Data.ID) || (c.Action != "place" && v.Data.ID != o.BrokerID) {
		a.observe(Unknown)
		return BrokerAck{Ambiguous: true}, Unknown
	}
	a.observe(nil)
	return BrokerAck{Report: Report{Version: 1, OrderID: o.ID, BrokerID: v.Data.ID, State: state, Filled: o.Filled, Observed: time.Now().UTC()}}, nil
}
