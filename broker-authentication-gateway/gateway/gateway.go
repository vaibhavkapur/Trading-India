// Package gateway is the embeddable entry point to the broker authentication
// gateway. An adapter in the same process opens a Gateway, asks for a scoped
// handle and uses the http.Client bound to that handle. It never sees a token.
//
// A Gateway runs in exactly one mode and keeps that mode's storage, secrets
// and transport apart from every other mode's:
//
//   - fixture and paper are offline. Every broker is the built-in synthetic
//     fixture broker, served in memory. There is no dialing transport at all.
//   - sandbox reaches only a broker's documented sandbox host (Upstox).
//   - live_read_only reaches the documented production hosts, needs an
//     explicit consent phrase, and can never hold or grant a write scope.
//
// There is no live execution mode and no way to point a mode at a different
// host.
package gateway

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/broker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/detrand"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/fixturebroker"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/httpapi"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/redact"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/service"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/store"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/internal/vault"
)

// Types re-exported so that callers outside this module can name them.
type (
	// Secret wraps a sensitive string so that it cannot be printed or logged.
	Secret = redact.Secret
	// AccessRequest is what a consumer states about itself when using a handle.
	AccessRequest = service.AccessRequest
	// Decision is the result of a dry-run access check.
	Decision = service.Decision
	// LoginTicket is returned when a redirect login starts.
	LoginTicket = service.LoginTicket
	// RevokeResult reports what a revocation achieved.
	RevokeResult = service.RevokeResult
	// SweepResult reports what an expiry sweep changed.
	SweepResult = service.SweepResult
	// Descriptor is the documented authorization profile of one broker.
	Descriptor = broker.Descriptor
)

// NewSecret wraps a sensitive string.
func NewSecret(raw string) Secret { return redact.NewSecret(raw) }

// LiveReadOnlyConsentPhrase must be supplied, exactly, to open a gateway in
// live_read_only mode. It records that the user is connecting their own
// accounts for read-only use.
const LiveReadOnlyConsentPhrase = "read-only-access-to-my-own-accounts"

// FixtureBrokerPath is where the synthetic broker's login pages are mounted on
// the gateway's own HTTP server in offline modes.
const FixtureBrokerPath = "/fixture-broker"

// AppCredentials are the user's own API app credentials at a broker.
type AppCredentials struct {
	ClientID     string
	ClientSecret Secret
	// BrokerClientID is needed up front by Dhan only.
	BrokerClientID string
}

// Config configures a Gateway.
type Config struct {
	Mode contract.Mode
	// DataDir is the root data directory. Each mode uses its own
	// subdirectory, with its own vault file and key derivation.
	DataDir string
	// PublicBaseURL is the gateway's own base URL, used for callbacks. It must
	// be a loopback URL in offline modes.
	PublicBaseURL string

	// Exactly one of VaultKeyFile and VaultPassphrase is required outside the
	// offline modes. In offline modes, where only synthetic secrets exist, a
	// key file is created in the data directory when neither is set.
	VaultKeyFile    string
	VaultPassphrase Secret

	// Apps holds broker app credentials for sandbox and live_read_only. It is
	// ignored in offline modes, which use the fixture's synthetic apps.
	Apps map[contract.Broker]AppCredentials

	// LiveReadOnlyConsent must equal LiveReadOnlyConsentPhrase in
	// live_read_only mode.
	LiveReadOnlyConsent string
	// SandboxEnabled must be set to use sandbox mode.
	SandboxEnabled bool

	// Logger receives operational logs. Every record passes through a
	// redacting handler first. Nil discards logs.
	Logger *slog.Logger

	SessionTTL    time.Duration
	CapabilityTTL time.Duration

	// Store overrides the default file store, for example with the PostgreSQL
	// store. It must be dedicated to this mode.
	Store store.Store

	// Clock and Deterministic are accepted in fixture mode only. They make
	// demos and tests reproducible.
	Clock         func() time.Time
	Deterministic bool

	// transport replaces the network transport in tests of the networked
	// modes. It is unexported: no caller outside this package can redirect a
	// mode's traffic, and the host allowlist applies to it all the same.
	transport http.RoundTripper
}

// Gateway is an open gateway. Its methods come from the embedded service.
type Gateway struct {
	*service.Service

	cfg      Config
	store    store.Store
	fixture  *fixturebroker.Server
	redactor *redact.Registry
	log      *slog.Logger
	dir      string
}

func cfgErr(format string, args ...any) error {
	return contract.Errorf(contract.CodeConfigInvalid, format, args...)
}

// validate checks the configuration for the mode and fails closed.
func (c *Config) validate() (*url.URL, error) {
	if !c.Mode.Valid() {
		return nil, cfgErr("unknown mode %q", c.Mode)
	}
	if c.DataDir == "" {
		return nil, cfgErr("a data directory is required")
	}
	if c.PublicBaseURL == "" {
		c.PublicBaseURL = "http://127.0.0.1:8787"
	}
	pub, err := url.Parse(c.PublicBaseURL)
	if err != nil || pub.Host == "" || pub.User != nil || pub.RawQuery != "" || pub.Fragment != "" || (pub.Path != "" && pub.Path != "/") {
		return nil, cfgErr("public base URL must be scheme://host[:port] with no path, query or credentials")
	}
	loopback := broker.IsLoopbackHost(pub.Host)
	switch {
	case pub.Scheme == "http" && !loopback:
		return nil, cfgErr("public base URL must be https unless it is a loopback address")
	case pub.Scheme != "http" && pub.Scheme != "https":
		return nil, cfgErr("public base URL must be http or https")
	case c.Mode.Offline() && !loopback:
		return nil, cfgErr("%s mode is offline; the public base URL must be a loopback address", c.Mode)
	}
	if c.Mode != contract.ModeFixture && (c.Clock != nil || c.Deterministic) {
		return nil, cfgErr("a custom clock or deterministic IDs are only allowed in fixture mode")
	}
	if c.VaultKeyFile != "" && !c.VaultPassphrase.IsZero() {
		return nil, cfgErr("set a vault key file or a vault passphrase, not both")
	}
	if !c.Mode.Offline() {
		if c.VaultKeyFile == "" && c.VaultPassphrase.IsZero() {
			return nil, cfgErr("%s mode needs a vault key file or passphrase", c.Mode)
		}
		if !c.VaultPassphrase.IsZero() && len(c.VaultPassphrase.Reveal()) < 16 {
			return nil, cfgErr("vault passphrase must be at least 16 characters")
		}
	}
	switch c.Mode {
	case contract.ModeSandbox:
		if !c.SandboxEnabled {
			return nil, cfgErr("sandbox mode is opt-in; enable it explicitly")
		}
	case contract.ModeLiveReadOnly:
		if c.LiveReadOnlyConsent != LiveReadOnlyConsentPhrase {
			return nil, cfgErr("live_read_only mode needs the explicit consent phrase")
		}
	}
	for b, app := range c.Apps {
		if _, err := contract.ParseBroker(string(b)); err != nil {
			return nil, err
		}
		if (app.ClientID == "") != app.ClientSecret.IsZero() {
			return nil, cfgErr("%s app credentials are incomplete", b)
		}
		if strings.HasPrefix(app.ClientID, "fxapp-") && !c.Mode.Offline() {
			return nil, cfgErr("%s is configured with fixture app credentials, which are not valid in %s mode", b, c.Mode)
		}
	}
	if !c.Mode.Offline() {
		// Checked here, before anything is created on disk.
		usable := 0
		for _, b := range contract.Brokers() {
			if _, ok := broker.DefaultEndpoints(b, c.Mode); !ok {
				continue
			}
			if _, configured := c.Apps[b]; configured || (c.Mode == contract.ModeSandbox && b == contract.BrokerUpstox) {
				usable++
			}
		}
		if usable == 0 {
			return nil, cfgErr("no broker is configured for %s mode", c.Mode)
		}
	}
	return pub, nil
}

// Open validates the configuration and opens a gateway.
func Open(ctx context.Context, cfg Config) (*Gateway, error) {
	pub, err := cfg.validate()
	if err != nil {
		return nil, err
	}
	reg := redact.NewRegistry()
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	if cfg.Logger != nil {
		logger = slog.New(redact.NewHandler(cfg.Logger.Handler(), reg))
	}
	clock := time.Now
	if cfg.Clock != nil {
		clock = cfg.Clock
	}

	// Storage and secrets live under a directory that belongs to this mode
	// alone. Both refuse to open another mode's files.
	dir := filepath.Join(cfg.DataDir, string(cfg.Mode))
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, contract.Wrap(contract.CodeConfigInvalid, err, "cannot create the data directory")
	}
	st := cfg.Store
	if st == nil {
		fs, err := store.OpenFile(dir, cfg.Mode)
		if err != nil {
			return nil, err
		}
		st = fs
	}
	fail := func(err error) (*Gateway, error) {
		_ = st.Close()
		return nil, err
	}

	src := vault.KeySource{KeyFile: cfg.VaultKeyFile, Passphrase: cfg.VaultPassphrase.Reveal()}
	if src.KeyFile == "" && src.Passphrase == "" {
		// Offline modes only (validate enforces it): synthetic secrets, local key.
		src.KeyFile = filepath.Join(dir, "vault.key")
		if _, err := os.Stat(src.KeyFile); errors.Is(err, os.ErrNotExist) {
			if err := vault.WriteKeyFile(src.KeyFile); err != nil {
				return fail(err)
			}
		}
	}
	reg.Add(src.Passphrase)
	vlt, err := vault.Open(dir, cfg.Mode, src, clock)
	if err != nil {
		return fail(err)
	}

	g := &Gateway{cfg: cfg, store: st, redactor: reg, log: logger, dir: dir}
	var transport http.RoundTripper // nil means a real, proxy-less transport
	endpoints := map[contract.Broker]broker.Endpoints{}
	apps := map[contract.Broker]broker.AppCredentials{}

	if cfg.Mode.Offline() {
		fx, err := fixturebroker.New(clock)
		if err != nil {
			return fail(err)
		}
		base := strings.TrimSuffix(pub.String(), "/") + FixtureBrokerPath
		if transport, err = fx.Transport(base); err != nil {
			return fail(err)
		}
		g.fixture = fx
		fx.SetMountPath(FixtureBrokerPath)
		for _, b := range contract.Brokers() {
			endpoints[b] = broker.FixtureEndpoints(b, base)
			apps[b] = fx.App(b)
			fx.SetRedirectURL(b, strings.TrimSuffix(pub.String(), "/")+"/callback/"+string(b))
		}
	} else {
		transport = cfg.transport
		for _, b := range contract.Brokers() {
			ep, ok := broker.DefaultEndpoints(b, cfg.Mode)
			if !ok {
				continue
			}
			app, configured := cfg.Apps[b]
			// Upstox sandbox tokens are generated by the user in the console
			// and imported, so that connector needs no app credentials.
			if !configured && !(cfg.Mode == contract.ModeSandbox && b == contract.BrokerUpstox) {
				continue
			}
			endpoints[b] = ep
			apps[b] = broker.AppCredentials{ClientID: app.ClientID, ClientSecret: app.ClientSecret, BrokerClientID: app.BrokerClientID}
		}
		if len(endpoints) == 0 {
			return fail(cfgErr("no broker is configured for %s mode", cfg.Mode))
		}
	}

	var svc *service.Service
	observe := func(o broker.Observation) {
		if svc != nil {
			svc.ObserveBrokerCall(o)
		}
	}
	conns := map[contract.Broker]broker.Connector{}
	limiters := map[contract.Broker]*broker.Limiter{}
	for b, ep := range endpoints {
		if !cfg.Mode.Offline() {
			limiters[b] = broker.NewLimiter(broker.DefaultRatePerSecond, broker.DefaultBurst)
		}
		app := apps[b]
		reg.Add(app.ClientID, app.BrokerClientID)
		reg.AddSecret(app.ClientSecret)
		hc := broker.NewClient(broker.HostPolicy{Mode: cfg.Mode, Hosts: ep.Hosts()}, transport)
		hc.Observe = observe
		hc.Limiter = limiters[b]
		conn, err := broker.New(b, broker.Config{Mode: cfg.Mode, Endpoints: ep, App: app, HTTP: hc, Now: clock})
		if err != nil {
			return fail(err)
		}
		conns[b] = conn
	}

	opts := service.Options{
		Mode: cfg.Mode, Store: st, Vault: vlt, Connectors: conns, Logger: logger, Redactor: reg,
		Now: clock, CallbackBaseURL: pub.String(), SessionTTL: cfg.SessionTTL, CapabilityTTL: cfg.CapabilityTTL,
		Transport: transport, Limiters: limiters,
	}
	if cfg.Deterministic {
		opts.Entropy = detrand.New("bag-gateway-deterministic-ids")
	}
	svc, err = service.New(opts)
	if err != nil {
		return fail(err)
	}
	g.Service = svc
	logger.Info("gateway opened", "mode", string(cfg.Mode), "store", st.Kind(), "vault", vlt.Kind(), "brokers", len(conns))
	return g, nil
}

// Close releases the store.
func (g *Gateway) Close() error { return g.store.Close() }

// Dir is this mode's data directory.
func (g *Gateway) Dir() string { return g.dir }

// Fixture returns the synthetic broker in offline modes and nil otherwise.
// Tests and the demo use it to play the user's part on the broker's login
// page and to count the requests the broker received.
func (g *Gateway) Fixture() *fixturebroker.Server { return g.fixture }

// FixtureConsent plays the user's part on the synthetic broker's login page:
// it opens the authorization URL and approves or denies. It returns the URL
// the broker redirects the browser to. It exists in offline modes only; with
// a real broker the user does this themselves, in their own browser.
func (g *Gateway) FixtureConsent(authURL string, approve bool) (string, error) {
	if g.fixture == nil {
		return "", contract.Errorf(contract.CodeModeUnsupported, "there is no fixture broker in %s mode", g.cfg.Mode)
	}
	base := strings.TrimSuffix(g.cfg.PublicBaseURL, "/") + FixtureBrokerPath
	rest, ok := strings.CutPrefix(authURL, base+"/")
	if !ok {
		return "", contract.Errorf(contract.CodeHostNotAllowed, "authorization URL does not point at the fixture broker")
	}
	redirect, err := g.fixture.Consent("/"+rest, approve)
	if err != nil {
		return "", contract.Errorf(contract.CodeSourceUnavailable, "fixture broker login page failed")
	}
	return redirect, nil
}

// KnownSecrets lists every secret value the gateway's redactor knows about.
// Leak checks use it; it must not be logged.
func (g *Gateway) KnownSecrets() []string { return g.redactor.Values() }

// Scrub removes known secrets from a string.
func (g *Gateway) Scrub(s string) string { return g.redactor.Scrub(s) }

// Descriptors returns the documented authorization profile of every broker.
func Descriptors() []Descriptor { return broker.Descriptors() }

// MatrixMarkdown renders the dated broker authorization matrix.
func MatrixMarkdown() string { return broker.MatrixMarkdown() }

// HandlerOptions configures the HTTP API.
type HandlerOptions struct {
	// AdminToken guards the administrative endpoints. Empty disables them.
	AdminToken Secret
	// ExtraHosts are additional Host header values to accept, for example
	// the listen address when it differs from the public base URL.
	ExtraHosts []string
}

// Handler returns the gateway's HTTP API: health, metrics, the login redirect
// and callback, and the token-guarded admin endpoints. In offline modes it
// also serves the synthetic broker's login pages.
func (g *Gateway) Handler(o HandlerOptions) (http.Handler, error) {
	g.redactor.AddSecret(o.AdminToken)
	var fx http.Handler
	if g.fixture != nil {
		fx = http.StripPrefix(FixtureBrokerPath, g.fixture.Handler())
	}
	return httpapi.New(httpapi.Options{
		Service:       g.Service,
		Logger:        g.log,
		PublicBaseURL: g.cfg.PublicBaseURL,
		AdminToken:    o.AdminToken,
		ExtraHosts:    o.ExtraHosts,
		Fixture:       fx,
		FixturePath:   FixtureBrokerPath,
		Descriptors:   broker.Descriptors(),
	})
}

// RunSweeper expires tokens and prunes sessions on an interval until the
// context ends. It never contacts a broker.
func (g *Gateway) RunSweeper(ctx context.Context, every time.Duration) {
	if every <= 0 {
		every = time.Minute
	}
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			if _, err := g.Sweep(ctx); err != nil {
				g.log.Error("sweep failed", "error", err)
			}
		}
	}
}
