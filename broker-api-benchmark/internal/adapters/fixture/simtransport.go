package fixture

import (
	"bytes"
	"crypto/tls"
	"errors"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"syscall"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/clock"
)

// SimTransport is an http.RoundTripper that answers from a Mock in virtual
// time. It opens no socket. It fires the same httptrace hooks a real
// transport would, so phase timing is exercised and exactly reproducible.
//
// One SimTransport models one connection pool of size one and must be used by
// a single task.
type SimTransport struct {
	clk  clock.Clock
	mock *Mock
	// fresh opens a new connection for every request.
	fresh     bool
	connected bool
}

// errConnReset mimics what the net package reports for a reset connection.
var errConnReset = &net.OpError{Op: "read", Net: "tcp", Err: syscall.ECONNRESET}

// RoundTrip implements http.RoundTripper.
func (t *SimTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	ctx := req.Context()
	trace := httptrace.ContextClientTrace(ctx)
	if trace == nil {
		trace = &httptrace.ClientTrace{}
	}
	sleep := func(d time.Duration) error { return t.clk.Sleep(ctx, d) }

	reused := t.connected && !t.fresh
	if !reused {
		t.connected = false
		// No DNS hooks fire: the simulated host is never resolved.
		rest := t.mock.script.REST
		if trace.ConnectStart != nil {
			trace.ConnectStart("tcp", req.URL.Host)
		}
		if err := sleep(rest.Connect.D()); err != nil {
			return nil, err
		}
		if trace.ConnectDone != nil {
			trace.ConnectDone("tcp", req.URL.Host, nil)
		}
		if req.URL.Scheme == "https" {
			if trace.TLSHandshakeStart != nil {
				trace.TLSHandshakeStart()
			}
			if err := sleep(rest.TLS.D()); err != nil {
				return nil, err
			}
			if trace.TLSHandshakeDone != nil {
				trace.TLSHandshakeDone(tls.ConnectionState{}, nil)
			}
		}
		t.connected = true
	}
	if trace.GotConn != nil {
		trace.GotConn(httptrace.GotConnInfo{Reused: reused})
	}

	out := t.mock.Handle(t.clk.Now(), req)
	if req.Body != nil {
		_ = req.Body.Close()
	}
	if out.Hang {
		// Wait for the caller's deadline; a hang without one would never end.
		t.connected = false
		if err := sleep(24 * time.Hour); err != nil {
			return nil, err
		}
		return nil, errors.New("fixture: request hung and the caller set no deadline")
	}
	if err := sleep(out.Latency); err != nil {
		t.connected = false
		return nil, err
	}
	if out.Reset {
		t.connected = false
		return nil, errConnReset
	}
	if trace.GotFirstResponseByte != nil {
		trace.GotFirstResponseByte()
	}
	return &http.Response{
		Status:        http.StatusText(out.Status),
		StatusCode:    out.Status,
		Proto:         "HTTP/1.1",
		ProtoMajor:    1,
		ProtoMinor:    1,
		Header:        out.Header,
		Body:          io.NopCloser(bytes.NewReader(out.Body)),
		ContentLength: int64(len(out.Body)),
		Request:       req,
	}, nil
}
