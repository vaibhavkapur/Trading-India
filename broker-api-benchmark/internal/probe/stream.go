package probe

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"time"

	"github.com/coder/websocket"
)

// FeedPath is where the fixture feed is served. The protocol ("fixture-feed/v1")
// is this project's own synthetic stand-in for a broker tick stream; it is not
// any broker's wire format.
const FeedPath = "/fixture-feed/v1"

// Tick is one message of a tick stream.
type Tick struct {
	// Seq is the feed's own sequence number, nil when the feed has none. It
	// is never synthesised on the receiving side.
	Seq *int64
	// SourceTs is the timestamp supplied by the feed, nil when it sent none.
	SourceTs *time.Time
}

// TickConn is an established stream.
type TickConn interface {
	// Next blocks for the next tick. It returns context.DeadlineExceeded when
	// the deadline of ctx passes first, and another error when the stream
	// ends. After any error the connection must be closed.
	Next(ctx context.Context) (Tick, error)
	Close() error
}

// TickSource opens streams.
type TickSource interface {
	// Connect performs the handshake. A rejected handshake is reported as a
	// *HandshakeError carrying the HTTP status.
	Connect(ctx context.Context) (TickConn, error)
}

// HandshakeError is a stream handshake rejected with an HTTP status.
type HandshakeError struct{ Status int }

func (e *HandshakeError) Error() string {
	return fmt.Sprintf("stream handshake rejected with HTTP %d", e.Status)
}

// ErrStreamClosed is returned by Next when the peer ended the stream.
var ErrStreamClosed = errors.New("stream closed by peer")

// WireTick is the JSON message of the fixture feed. Prices are fixed-point
// paise. SourceTsUnixMs is omitted when the feed supplies no timestamp.
type WireTick struct {
	Seq            *int64 `json:"seq,omitempty"`
	InstrumentID   string `json:"instrument_id"`
	LTPPaise       int64  `json:"ltp_paise"`
	SourceTsUnixMs *int64 `json:"source_ts_unix_ms,omitempty"`
}

// ToTick converts a wire message, leaving absent fields nil.
func (w WireTick) ToTick() Tick {
	t := Tick{Seq: w.Seq}
	if w.SourceTsUnixMs != nil {
		ts := time.UnixMilli(*w.SourceTsUnixMs).UTC()
		t.SourceTs = &ts
	}
	return t
}

// WSSource is a TickSource over a real websocket speaking the fixture feed.
type WSSource struct {
	URL        string
	Header     http.Header
	HTTPClient *http.Client
}

// Connect implements TickSource.
func (s *WSSource) Connect(ctx context.Context) (TickConn, error) {
	c, resp, err := websocket.Dial(ctx, s.URL, &websocket.DialOptions{HTTPClient: s.HTTPClient, HTTPHeader: s.Header})
	if err != nil {
		if resp != nil && resp.StatusCode != http.StatusSwitchingProtocols {
			return nil, &HandshakeError{Status: resp.StatusCode}
		}
		return nil, err
	}
	return &wsConn{c: c}, nil
}

type wsConn struct{ c *websocket.Conn }

func (w *wsConn) Next(ctx context.Context) (Tick, error) {
	_, data, err := w.c.Read(ctx)
	if err != nil {
		if ctxErr := ctx.Err(); ctxErr != nil {
			return Tick{}, ctxErr
		}
		return Tick{}, fmt.Errorf("%w: %v", ErrStreamClosed, err)
	}
	var wt WireTick
	if err := json.Unmarshal(data, &wt); err != nil {
		return Tick{}, fmt.Errorf("malformed tick: %w", err)
	}
	return wt.ToTick(), nil
}

func (w *wsConn) Close() error { return w.c.CloseNow() }
