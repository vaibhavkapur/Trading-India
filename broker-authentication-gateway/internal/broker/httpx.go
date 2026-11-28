package broker

import (
	"context"
	"errors"
	"io"
	"net"
	"net/http"
	"net/url"
	"slices"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
)

// HostPolicy decides which hosts a mode may talk to. It is the single place
// that stops a fixture or sandbox gateway from reaching a production host.
type HostPolicy struct {
	Mode contract.Mode
	// Hosts is the exact host[:port] allowlist.
	Hosts []string
}

// IsLoopbackHost reports whether a URL host (with optional port) is loopback.
func IsLoopbackHost(hostport string) bool {
	host := hostport
	if h, _, err := net.SplitHostPort(hostport); err == nil {
		host = h
	}
	if host == "localhost" {
		return true
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

// Check returns HOST_NOT_ALLOWED unless the URL is permitted for the mode.
func (p HostPolicy) Check(u *url.URL) error {
	if u == nil || u.Host == "" {
		return contract.Errorf(contract.CodeHostNotAllowed, "request has no host")
	}
	if u.User != nil {
		return contract.Errorf(contract.CodeHostNotAllowed, "URLs with embedded credentials are not allowed")
	}
	loopback := IsLoopbackHost(u.Host)
	if p.Mode.Offline() && !loopback {
		return contract.Errorf(contract.CodeHostNotAllowed, "mode %s may only reach loopback fixture hosts, not %s", p.Mode, u.Hostname())
	}
	if !slices.Contains(p.Hosts, u.Host) {
		return contract.Errorf(contract.CodeHostNotAllowed, "host %s is not in the %s allowlist", u.Hostname(), p.Mode)
	}
	switch u.Scheme {
	case "https":
	case "http":
		if !loopback {
			return contract.Errorf(contract.CodeHostNotAllowed, "plain HTTP is only allowed to loopback hosts")
		}
	default:
		return contract.Errorf(contract.CodeHostNotAllowed, "unsupported URL scheme")
	}
	return nil
}

// Response is a fully read broker response.
type Response struct {
	Status int
	Header http.Header
	Body   []byte
}

// Observation is reported for every broker call.
type Observation struct {
	Op       string
	Status   int
	Attempts int
	Duration time.Duration
	Err      error
}

// Client performs broker calls with a host allowlist, a deadline per attempt,
// bounded retries for safe reads only, a response size cap and no redirects.
type Client struct {
	HTTP       *http.Client
	Policy     HostPolicy
	Timeout    time.Duration
	MaxRetries int
	Backoff    time.Duration
	MaxBody    int64
	Sleep      func(context.Context, time.Duration) error
	Observe    func(Observation)
	// Limiter, when set, paces every attempt, retries included.
	Limiter *Limiter
}

// NewClient builds a client with conservative defaults.
func NewClient(policy HostPolicy, rt http.RoundTripper) *Client {
	if rt == nil {
		tr := http.DefaultTransport.(*http.Transport).Clone()
		tr.Proxy = nil // never route credentials through an ambient proxy
		rt = tr
	}
	return &Client{
		HTTP: &http.Client{
			Transport:     rt,
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		},
		Policy:     policy,
		Timeout:    10 * time.Second,
		MaxRetries: 2,
		Backoff:    200 * time.Millisecond,
		MaxBody:    1 << 20,
		Sleep:      sleepCtx,
	}
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-t.C:
		return nil
	}
}

// Do sends a request. Only GET requests flagged safeRead are retried, and only
// on transport errors or 502/503/504. Token exchanges and every write are sent
// at most once: a second attempt after an ambiguous failure could reuse a
// single-use code or duplicate a side effect.
func (c *Client) Do(ctx context.Context, op string, req *http.Request, safeRead bool) (*Response, error) {
	start := time.Now()
	attempts := 0
	resp, err := c.do(ctx, req, safeRead && req.Method == http.MethodGet && req.Body == nil, &attempts)
	if c.Observe != nil {
		o := Observation{Op: op, Attempts: attempts, Duration: time.Since(start), Err: err}
		if resp != nil {
			o.Status = resp.Status
		}
		c.Observe(o)
	}
	return resp, err
}

func (c *Client) do(ctx context.Context, req *http.Request, retry bool, attempts *int) (*Response, error) {
	if err := c.Policy.Check(req.URL); err != nil {
		return nil, err
	}
	max := 1
	if retry {
		max += c.MaxRetries
	}
	var lastErr error
	for i := 0; i < max; i++ {
		if i > 0 {
			if err := c.Sleep(ctx, c.Backoff<<(i-1)); err != nil {
				return nil, contract.Wrap(contract.CodeSourceUnavailable, err, "broker call cancelled").AsRetryable()
			}
		}
		if err := c.Limiter.Wait(ctx); err != nil {
			return nil, err
		}
		*attempts = i + 1
		resp, err := c.once(ctx, req)
		if err != nil {
			lastErr = err
			if ctx.Err() != nil {
				break
			}
			continue
		}
		if retry && i < max-1 && (resp.Status == 502 || resp.Status == 503 || resp.Status == 504) {
			lastErr = contract.Errorf(contract.CodeSourceUnavailable, "broker returned HTTP %d", resp.Status).AsRetryable()
			continue
		}
		return resp, nil
	}
	return nil, lastErr
}

func (c *Client) once(ctx context.Context, req *http.Request) (*Response, error) {
	actx, cancel := context.WithTimeout(ctx, c.Timeout)
	defer cancel()
	res, err := c.HTTP.Do(req.Clone(actx))
	if err != nil {
		return nil, sanitizeTransportError(req, err)
	}
	defer res.Body.Close()
	body, err := io.ReadAll(io.LimitReader(res.Body, c.MaxBody+1))
	if err != nil {
		return nil, sanitizeTransportError(req, err)
	}
	if int64(len(body)) > c.MaxBody {
		return nil, contract.Errorf(contract.CodeSourceUnavailable, "broker response exceeded %d bytes", c.MaxBody)
	}
	return &Response{Status: res.StatusCode, Header: res.Header, Body: body}, nil
}

// sanitizeTransportError drops the request URL from transport errors. Go's
// *url.Error prints the full URL, and some broker calls (Kite logout, Dhan
// consent) carry credentials in the query string.
func sanitizeTransportError(req *http.Request, err error) error {
	reason := "transport error"
	var ue *url.Error
	switch {
	case errors.Is(err, context.DeadlineExceeded) || (errors.As(err, &ue) && ue.Timeout()):
		reason = "timed out"
	case errors.Is(err, context.Canceled):
		reason = "cancelled"
	default:
		var ne *net.OpError
		if errors.As(err, &ne) {
			reason = "network error during " + ne.Op
		}
	}
	return contract.Errorf(contract.CodeSourceUnavailable, "%s %s: %s", req.Method, req.URL.Hostname(), reason).AsRetryable()
}
