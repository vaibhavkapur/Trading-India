// Package mode is the flagship's mode guard.
//
// The trading mode is an immutable property of a process, a store and every
// record. The flagship has no live-execution mode: "live" is not a value the
// type can hold, and Parse rejects it. Outbound network access is denied by
// default and granted only through an explicit host/method/path allowlist that
// is empty in fixture and paper modes.
package mode

import (
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
)

// Mode is one of the four supported trading modes.
type Mode string

const (
	Fixture      Mode = "fixture"        // deterministic, offline, synthetic
	Paper        Mode = "paper"          // virtual accounts + single paper matcher
	LiveReadOnly Mode = "live_read_only" // authorised own-account reads, no write transport
	Sandbox      Mode = "sandbox"        // isolated, opt-in broker sandbox host
)

// EnvVar is the environment variable that selects the mode.
const EnvVar = "TRADING_MODE"

var (
	// ErrLiveProhibited is returned for any attempt to select live execution.
	ErrLiveProhibited = errors.New("mode: live execution is not implemented and cannot be enabled")
	// ErrUnknown is returned for an unrecognised mode string.
	ErrUnknown = errors.New("mode: unknown trading mode")
	// ErrCrossMode is returned when a record's mode differs from the process mode.
	ErrCrossMode = errors.New("mode: record mode does not match process mode")
	// ErrEgressDenied is returned when an outbound request is not allowlisted.
	ErrEgressDenied = errors.New("mode: outbound request denied by egress policy")
	// ErrNotImplemented is returned for modes the flagship release does not activate.
	ErrNotImplemented = errors.New("mode: mode is defined but not activated in this release")
)

// Parse converts a string into a Mode. Empty means Fixture (the safe default).
func Parse(s string) (Mode, error) {
	switch m := Mode(strings.TrimSpace(s)); m {
	case "":
		return Fixture, nil
	case Fixture, Paper, LiveReadOnly, Sandbox:
		return m, nil
	case "live", "production", "prod", "real":
		return "", ErrLiveProhibited
	default:
		return "", fmt.Errorf("%w: %q", ErrUnknown, s)
	}
}

// FromEnv reads TRADING_MODE. The public release activates fixture and paper
// only; live_read_only and sandbox are recognised (so their records can be
// rejected precisely) but refuse to start without their dedicated opt-in.
func FromEnv() (Mode, error) {
	m, err := Parse(os.Getenv(EnvVar))
	if err != nil {
		return "", err
	}
	if !m.Activated() {
		return "", fmt.Errorf("%w: %s", ErrNotImplemented, m)
	}
	return m, nil
}

// Activated reports whether this release can run a process in the mode.
func (m Mode) Activated() bool { return m == Fixture || m == Paper }

// AllowsSimulatedOrders reports whether the paper execution path may run.
func (m Mode) AllowsSimulatedOrders() bool { return m == Fixture || m == Paper }

// AllowsBrokerWrites is false for every mode this release activates. Sandbox
// would be the only mode with a (sandbox-host-only) write transport.
func (m Mode) AllowsBrokerWrites() bool { return false }

// Check rejects a record whose mode tag differs from the process mode.
func (m Mode) Check(record string) error {
	r, err := Parse(record)
	if err != nil {
		return err
	}
	if record == "" {
		return fmt.Errorf("%w: record has no mode tag", ErrCrossMode)
	}
	if r != m {
		return fmt.Errorf("%w: record=%s process=%s", ErrCrossMode, r, m)
	}
	return nil
}

// Rule allows one exact host/method/path-prefix combination.
type Rule struct {
	Host       string `json:"host"`        // exact host[:port]
	Method     string `json:"method"`      // exact HTTP method
	PathPrefix string `json:"path_prefix"` // must start with "/"
}

// EgressPolicy is a deny-by-default outbound allowlist bound to a mode.
type EgressPolicy struct {
	Mode  Mode
	Rules []Rule
}

// LocalPolicy returns the fixture/paper policy: loopback service-to-service
// calls on the given registered ports only; nothing else leaves the machine.
func LocalPolicy(m Mode, ports ...int) EgressPolicy {
	p := EgressPolicy{Mode: m}
	for _, port := range ports {
		for _, method := range []string{http.MethodGet, http.MethodPost} {
			p.Rules = append(p.Rules, Rule{Host: fmt.Sprintf("127.0.0.1:%d", port), Method: method, PathPrefix: "/"})
		}
	}
	return p
}

// Allow reports whether the request is permitted.
func (p EgressPolicy) Allow(method string, u *url.URL) error {
	if u == nil {
		return ErrEgressDenied
	}
	if (p.Mode == Fixture || p.Mode == Paper) && !isLoopback(u.Hostname()) {
		return fmt.Errorf("%w: %s mode never leaves loopback (%s %s)", ErrEgressDenied, p.Mode, method, u.Host)
	}
	for _, r := range p.Rules {
		if r.Host == u.Host && r.Method == method && strings.HasPrefix(u.Path, r.PathPrefix) && strings.HasPrefix(r.PathPrefix, "/") {
			return nil
		}
	}
	return fmt.Errorf("%w: %s %s%s", ErrEgressDenied, method, u.Host, u.Path)
}

func isLoopback(host string) bool {
	if host == "localhost" {
		return true
	}
	ip := net.ParseIP(host)
	return ip != nil && ip.IsLoopback()
}

// Transport wraps an http.RoundTripper and enforces the policy on every
// request, including redirects (each hop is a new RoundTrip).
type Transport struct {
	Policy EgressPolicy
	Base   http.RoundTripper
}

// RoundTrip implements http.RoundTripper.
func (t *Transport) RoundTrip(req *http.Request) (*http.Response, error) {
	if err := t.Policy.Allow(req.Method, req.URL); err != nil {
		return nil, err
	}
	base := t.Base
	if base == nil {
		base = http.DefaultTransport
	}
	return base.RoundTrip(req)
}

// Client returns an *http.Client that can only reach allowlisted endpoints.
func (p EgressPolicy) Client() *http.Client {
	return &http.Client{Transport: &Transport{Policy: p}}
}
