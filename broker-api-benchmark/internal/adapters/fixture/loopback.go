package fixture

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"time"

	"github.com/coder/websocket"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/probe"
)

// Loopback serves a Mock over real sockets on 127.0.0.1, with TLS, in real
// time. It exists so that the timing of the real HTTP and websocket stacks is
// exercised; it never listens on a non-loopback address.
type Loopback struct {
	srv    *httptest.Server
	mock   *Mock
	ctx    context.Context
	cancel context.CancelFunc
}

// NewLoopback starts a TLS server for the mock.
func NewLoopback(m *Mock) *Loopback {
	l := &Loopback{mock: m}
	l.ctx, l.cancel = context.WithCancel(context.Background())
	mux := http.NewServeMux()
	mux.HandleFunc(probe.FeedPath, l.serveFeed)
	mux.HandleFunc("/", l.serveREST)
	l.srv = httptest.NewTLSServer(mux)
	return l
}

// URL is the base URL of the server, for example https://127.0.0.1:53211.
func (l *Loopback) URL() string { return l.srv.URL }

// Transport returns a transport that trusts the server's certificate.
func (l *Loopback) Transport(fresh bool) *http.Transport {
	tr := l.srv.Client().Transport.(*http.Transport).Clone()
	tr.DisableKeepAlives = fresh
	// HTTP/1.1 keeps one request per connection, which is what the phase
	// timings assume, and allows the mock to reset a connection.
	tr.ForceAttemptHTTP2 = false
	return tr
}

// Close stops the server and every open stream.
func (l *Loopback) Close() {
	l.cancel()
	l.srv.CloseClientConnections()
	l.srv.Close()
}

// wait sleeps until t or until ctx ends; it reports whether t was reached.
func wait(ctx context.Context, t time.Time) bool {
	d := time.Until(t)
	if d <= 0 {
		return ctx.Err() == nil
	}
	timer := time.NewTimer(d)
	defer timer.Stop()
	select {
	case <-timer.C:
		return true
	case <-ctx.Done():
		return false
	}
}

func (l *Loopback) requestContext(r *http.Request) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithCancel(r.Context())
	stop := context.AfterFunc(l.ctx, cancel)
	return ctx, func() { stop(); cancel() }
}

func (l *Loopback) serveREST(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := l.requestContext(r)
	defer cancel()
	out := l.mock.Handle(time.Now(), r)
	if out.Hang {
		<-ctx.Done()
		return
	}
	if !wait(ctx, time.Now().Add(out.Latency)) {
		return
	}
	if out.Reset {
		if hj, ok := w.(http.Hijacker); ok {
			if conn, _, err := hj.Hijack(); err == nil {
				_ = conn.Close()
				return
			}
		}
		panic(http.ErrAbortHandler)
	}
	for k, v := range out.Header {
		w.Header()[k] = v
	}
	w.WriteHeader(out.Status)
	_, _ = w.Write(out.Body)
}

func (l *Loopback) serveFeed(w http.ResponseWriter, r *http.Request) {
	f := l.mock.feed()
	arrived := time.Since(f.epoch)
	if r.Header.Get("Authorization") != "Bearer "+l.mock.cred["access_token"].Reveal() {
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}
	if !f.scripted() {
		http.Error(w, "no stream scripted", http.StatusNotFound)
		return
	}
	if st := f.rejectStatus(arrived); st != 0 {
		http.Error(w, strings.ToLower(http.StatusText(st)), st)
		return
	}
	c, err := websocket.Accept(w, r, nil)
	if err != nil {
		return
	}
	defer func() { _ = c.CloseNow() }()
	ctx, cancel := l.requestContext(r)
	defer cancel()
	ctx = c.CloseRead(ctx) // ends when the client goes away

	connected := time.Since(f.epoch)
	for k := f.firstTick(connected); ; k++ {
		gen := f.genOffset(k)
		deliver := gen + f.delay(k)
		if d, ok := f.nextDrop(connected); ok && d <= deliver {
			wait(ctx, f.epoch.Add(d))
			return // the deferred CloseNow drops the connection abruptly
		}
		if f.stalled(gen) {
			continue
		}
		if !wait(ctx, f.epoch.Add(deliver)) {
			return
		}
		data, _ := json.Marshal(f.wire(k))
		if err := c.Write(ctx, websocket.MessageText, data); err != nil {
			return
		}
	}
}
