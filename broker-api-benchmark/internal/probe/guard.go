// Package probe performs one timed exchange with a broker: an HTTP request
// broken into phases, or a tick stream connection.
package probe

import (
	"net/http"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/adapters/brokers"
	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

// Guard is the transport boundary that keeps the benchmark read-only. It lets
// a request through only when scheme and host match exactly and the method and
// path are one of the adapter's declared read endpoints. Everything else,
// including any order or funds endpoint, is refused before any I/O happens.
type Guard struct {
	next    http.RoundTripper
	scheme  string
	host    string
	allowed map[string]bool
}

// NewGuard wraps next. baseURL fixes the allowed scheme and host; profile
// supplies the allowed endpoints.
func NewGuard(next http.RoundTripper, baseURL string, profile brokers.Profile) (*Guard, error) {
	req, err := http.NewRequest(http.MethodGet, baseURL, nil)
	if err != nil || req.URL.Host == "" {
		return nil, domain.EF(domain.CodeInvalidInput, "base_url", "invalid base URL %q", baseURL)
	}
	g := &Guard{next: next, scheme: req.URL.Scheme, host: req.URL.Host, allowed: map[string]bool{}}
	for _, e := range profile.Endpoints {
		g.allowed[e.String()] = true
	}
	return g, nil
}

// RoundTrip implements http.RoundTripper.
func (g *Guard) RoundTrip(req *http.Request) (*http.Response, error) {
	if req.URL.Scheme != g.scheme || req.URL.Host != g.host {
		return nil, domain.E(domain.CodeHostNotAllowed, "request to %s://%s refused: only %s://%s is allowed",
			req.URL.Scheme, req.URL.Host, g.scheme, g.host)
	}
	if !g.allowed[req.Method+" "+req.URL.Path] {
		return nil, domain.E(domain.CodeWriteBlocked, "%s %s is not an allowlisted read endpoint", req.Method, req.URL.Path)
	}
	return g.next.RoundTrip(req)
}

// NewClient returns an HTTP client that sends everything through the guard
// and never follows redirects (a redirect could leave the allowed host).
func NewClient(g *Guard) *http.Client {
	return &http.Client{
		Transport:     g,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}
