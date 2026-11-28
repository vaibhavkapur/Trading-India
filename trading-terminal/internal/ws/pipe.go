package ws

import (
	"context"
	"net"
	"net/http"
	"sync"
)

// PipeListener is an in-memory net.Listener using net.Pipe so full HTTP/1.1 and RFC 6455 WebSocket
// servers and clients run end-to-end without opening OS TCP ports or requiring network permissions.
type PipeListener struct {
	ch     chan net.Conn
	closed chan struct{}
	once   sync.Once
}

func NewPipeListener() *PipeListener {
	return &PipeListener{
		ch:     make(chan net.Conn, 16),
		closed: make(chan struct{}),
	}
}

func (p *PipeListener) Accept() (net.Conn, error) {
	select {
	case c := <-p.ch:
		return c, nil
	case <-p.closed:
		return nil, net.ErrClosed
	}
}

func (p *PipeListener) Close() error {
	p.once.Do(func() {
		close(p.closed)
	})
	return nil
}

func (p *PipeListener) Addr() net.Addr {
	return pipeAddr("in-memory-pipe:8086")
}

func (p *PipeListener) DialContext(ctx context.Context, _, _ string) (net.Conn, error) {
	select {
	case <-p.closed:
		return nil, net.ErrClosed
	case <-ctx.Done():
		return nil, ctx.Err()
	default:
	}
	clientConn, serverConn := net.Pipe()
	select {
	case p.ch <- serverConn:
		return clientConn, nil
	case <-p.closed:
		_ = clientConn.Close()
		_ = serverConn.Close()
		return nil, net.ErrClosed
	case <-ctx.Done():
		_ = clientConn.Close()
		_ = serverConn.Close()
		return nil, ctx.Err()
	}
}

// HTTPClient returns an *http.Client routed through this in-memory PipeListener.
func (p *PipeListener) HTTPClient() *http.Client {
	return &http.Client{
		Transport: &http.Transport{
			DialContext: p.DialContext,
		},
	}
}

type pipeAddr string

func (a pipeAddr) Network() string { return "pipe" }
func (a pipeAddr) String() string  { return string(a) }
