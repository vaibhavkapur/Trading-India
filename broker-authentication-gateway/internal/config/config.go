// Package config reads the gateway's settings from environment variables and
// validates them. Unknown AUTHGW_ variables are an error, so a misspelt
// setting cannot silently fall back to a default.
package config

import (
	"log/slog"
	"net"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway"
)

// Defaults.
const (
	DefaultListenAddr = "127.0.0.1:8787"
	DefaultDataDir    = ".authgw"
)

// Var documents one environment variable.
type Var struct {
	Name    string
	Default string
	Secret  bool
	Help    string
}

// Vars lists every variable the gateway reads. .env.example is checked against
// it by a test.
func Vars() []Var {
	return []Var{
		{"TRADING_MODE", "fixture", false, "fixture, paper, sandbox or live_read_only. There is no live execution mode."},
		{"AUTHGW_DATA_DIR", DefaultDataDir, false, "Root data directory. Each mode keeps its own subdirectory."},
		{"AUTHGW_LISTEN_ADDR", DefaultListenAddr, false, "Listen address. Must be a loopback address."},
		{"AUTHGW_PUBLIC_BASE_URL", "", false, "Base URL registered with brokers for callbacks. Defaults to http://<listen addr>."},
		{"AUTHGW_VAULT_KEY_FILE", "", false, "Path to the vault key file (authgateway genkey). Required outside offline modes unless a passphrase is set."},
		{"AUTHGW_VAULT_PASSPHRASE", "", true, "Vault passphrase, at least 16 characters. Alternative to the key file."},
		{"AUTHGW_ADMIN_TOKEN", "", true, "Bearer token for the admin HTTP endpoints, at least 32 characters. Unset disables them."},
		{"AUTHGW_STORE", "file", false, "file or postgres. postgres needs the authgateway-pg binary."},
		{"AUTHGW_POSTGRES_DSN", "", true, "PostgreSQL connection string, when AUTHGW_STORE=postgres."},
		{"AUTHGW_LOG_LEVEL", "info", false, "debug, info, warn or error."},
		{"AUTHGW_LOG_FORMAT", "json", false, "json or text."},
		{"AUTHGW_SESSION_TTL", "10m", false, "How long a started login may take to complete."},
		{"AUTHGW_CAPABILITY_TTL", "12h", false, "How long a capability snapshot stays current."},
		{"AUTHGW_SWEEP_INTERVAL", "1m", false, "How often expired tokens are purged."},
		{"AUTHGW_SANDBOX_ENABLED", "false", false, "Must be true to use sandbox mode."},
		{"AUTHGW_LIVE_READ_ONLY_CONSENT", "", false, "Must be the exact consent phrase to use live_read_only mode. See README."},
		{"AUTHGW_UPSTOX_CLIENT_ID", "", false, "Upstox app API key."},
		{"AUTHGW_UPSTOX_CLIENT_SECRET", "", true, "Upstox app API secret."},
		{"AUTHGW_ZERODHA_API_KEY", "", false, "Kite Connect API key."},
		{"AUTHGW_ZERODHA_API_SECRET", "", true, "Kite Connect API secret."},
		{"AUTHGW_DHAN_APP_ID", "", false, "DhanHQ app ID (API key)."},
		{"AUTHGW_DHAN_APP_SECRET", "", true, "DhanHQ app secret."},
		{"AUTHGW_DHAN_CLIENT_ID", "", false, "Dhan client ID, needed to start Dhan's consent flow."},
		{"AUTHGW_GROWW_API_KEY", "", false, "Groww API key."},
		{"AUTHGW_GROWW_API_SECRET", "", true, "Groww API secret."},
	}
}

// Settings is the validated configuration.
type Settings struct {
	Gateway       gateway.Config
	ListenAddr    string
	AdminToken    gateway.Secret
	LogLevel      slog.Level
	LogFormat     string
	SweepInterval time.Duration
	StoreKind     string
	PostgresDSN   gateway.Secret
}

func bad(format string, args ...any) error {
	return contract.Errorf(contract.CodeConfigInvalid, format, args...)
}

// FromEnviron parses "KEY=value" pairs as returned by os.Environ.
func FromEnviron(environ []string) (Settings, error) {
	known := map[string]Var{}
	for _, v := range Vars() {
		known[v.Name] = v
	}
	env := map[string]string{}
	var unknown []string
	for _, kv := range environ {
		k, v, ok := strings.Cut(kv, "=")
		if !ok {
			continue
		}
		if _, isKnown := known[k]; isKnown {
			env[k] = strings.TrimSpace(v)
		} else if strings.HasPrefix(k, "AUTHGW_") {
			unknown = append(unknown, k)
		}
	}
	if len(unknown) > 0 {
		sort.Strings(unknown)
		return Settings{}, bad("unknown setting(s): %s", strings.Join(unknown, ", "))
	}
	get := func(name string) string {
		if v := env[name]; v != "" {
			return v
		}
		return known[name].Default
	}

	var s Settings
	mode, err := contract.ParseMode(get("TRADING_MODE"))
	if err != nil {
		return s, bad("TRADING_MODE: unknown mode %q (want fixture, paper, sandbox or live_read_only)", get("TRADING_MODE"))
	}

	s.ListenAddr = get("AUTHGW_LISTEN_ADDR")
	host, port, err := net.SplitHostPort(s.ListenAddr)
	if err != nil || port == "" {
		return s, bad("AUTHGW_LISTEN_ADDR must be host:port")
	}
	if ip := net.ParseIP(host); host != "localhost" && (ip == nil || !ip.IsLoopback()) {
		return s, bad("AUTHGW_LISTEN_ADDR must be a loopback address; the gateway does not listen on the network")
	}

	dur := func(name string, min, max time.Duration) (time.Duration, error) {
		d, err := time.ParseDuration(get(name))
		if err != nil || d < min || d > max {
			return 0, bad("%s must be a duration between %s and %s", name, min, max)
		}
		return d, nil
	}
	sessionTTL, err := dur("AUTHGW_SESSION_TTL", time.Minute, 30*time.Minute)
	if err != nil {
		return s, err
	}
	capTTL, err := dur("AUTHGW_CAPABILITY_TTL", time.Minute, 24*time.Hour)
	if err != nil {
		return s, err
	}
	if s.SweepInterval, err = dur("AUTHGW_SWEEP_INTERVAL", time.Second, time.Hour); err != nil {
		return s, err
	}

	switch strings.ToLower(get("AUTHGW_LOG_LEVEL")) {
	case "debug":
		s.LogLevel = slog.LevelDebug
	case "info":
		s.LogLevel = slog.LevelInfo
	case "warn":
		s.LogLevel = slog.LevelWarn
	case "error":
		s.LogLevel = slog.LevelError
	default:
		return s, bad("AUTHGW_LOG_LEVEL must be debug, info, warn or error")
	}
	s.LogFormat = strings.ToLower(get("AUTHGW_LOG_FORMAT"))
	if s.LogFormat != "json" && s.LogFormat != "text" {
		return s, bad("AUTHGW_LOG_FORMAT must be json or text")
	}

	sandbox, err := strconv.ParseBool(get("AUTHGW_SANDBOX_ENABLED"))
	if err != nil {
		return s, bad("AUTHGW_SANDBOX_ENABLED must be true or false")
	}

	s.StoreKind = strings.ToLower(get("AUTHGW_STORE"))
	s.PostgresDSN = gateway.NewSecret(env["AUTHGW_POSTGRES_DSN"])
	switch s.StoreKind {
	case "file":
		if !s.PostgresDSN.IsZero() {
			return s, bad("AUTHGW_POSTGRES_DSN is set but AUTHGW_STORE is file")
		}
	case "postgres":
		if s.PostgresDSN.IsZero() {
			return s, bad("AUTHGW_STORE=postgres needs AUTHGW_POSTGRES_DSN")
		}
	default:
		return s, bad("AUTHGW_STORE must be file or postgres")
	}

	s.AdminToken = gateway.NewSecret(env["AUTHGW_ADMIN_TOKEN"])
	if !s.AdminToken.IsZero() && len(s.AdminToken.Reveal()) < 32 {
		return s, bad("AUTHGW_ADMIN_TOKEN must be at least 32 characters")
	}

	apps := map[contract.Broker]gateway.AppCredentials{}
	add := func(b contract.Broker, idVar, secretVar, clientVar string) error {
		id, secret := env[idVar], env[secretVar]
		client := ""
		if clientVar != "" {
			client = env[clientVar]
		}
		if id == "" && secret == "" && client == "" {
			return nil
		}
		if id == "" || secret == "" {
			return bad("%s and %s must be set together", idVar, secretVar)
		}
		if mode.Offline() {
			return bad("%s is set, but %s mode is offline and uses only the synthetic fixture apps; remove real broker credentials from this environment", idVar, mode)
		}
		apps[b] = gateway.AppCredentials{ClientID: id, ClientSecret: gateway.NewSecret(secret), BrokerClientID: client}
		return nil
	}
	for _, a := range []struct {
		b                 contract.Broker
		id, secret, extra string
	}{
		{contract.BrokerUpstox, "AUTHGW_UPSTOX_CLIENT_ID", "AUTHGW_UPSTOX_CLIENT_SECRET", ""},
		{contract.BrokerZerodha, "AUTHGW_ZERODHA_API_KEY", "AUTHGW_ZERODHA_API_SECRET", ""},
		{contract.BrokerDhan, "AUTHGW_DHAN_APP_ID", "AUTHGW_DHAN_APP_SECRET", "AUTHGW_DHAN_CLIENT_ID"},
		{contract.BrokerGroww, "AUTHGW_GROWW_API_KEY", "AUTHGW_GROWW_API_SECRET", ""},
	} {
		if err := add(a.b, a.id, a.secret, a.extra); err != nil {
			return s, err
		}
	}

	pub := env["AUTHGW_PUBLIC_BASE_URL"]
	if pub == "" {
		pub = "http://" + s.ListenAddr
	}
	s.Gateway = gateway.Config{
		Mode:                mode,
		DataDir:             get("AUTHGW_DATA_DIR"),
		PublicBaseURL:       pub,
		VaultKeyFile:        env["AUTHGW_VAULT_KEY_FILE"],
		VaultPassphrase:     gateway.NewSecret(env["AUTHGW_VAULT_PASSPHRASE"]),
		Apps:                apps,
		LiveReadOnlyConsent: env["AUTHGW_LIVE_READ_ONLY_CONSENT"],
		SandboxEnabled:      sandbox,
		SessionTTL:          sessionTTL,
		CapabilityTTL:       capTTL,
	}
	return s, nil
}

// ExampleEnv renders .env.example: every variable with its default and no
// credential values. A test keeps the checked-in file identical to it.
func ExampleEnv() string {
	var b strings.Builder
	b.WriteString("# Broker authentication gateway settings. Names and defaults only.\n")
	b.WriteString("# Generated by `authgateway env --example`; do not edit by hand.\n")
	b.WriteString("#\n")
	b.WriteString("# Copy to .env (which is git-ignored) and export it into the shell that runs\n")
	b.WriteString("# the gateway. Never put a real key, secret, token or client ID in this file.\n")
	b.WriteString("# The default fixture mode needs none of these.\n")
	for _, v := range Vars() {
		b.WriteString("\n# " + v.Help + "\n")
		switch {
		case v.Secret:
			b.WriteString("# Secret: set it in your shell or secret manager, not in a committed file.\n")
			b.WriteString("# " + v.Name + "=\n")
		case v.Default == "":
			b.WriteString("# " + v.Name + "=\n")
		default:
			b.WriteString(v.Name + "=" + v.Default + "\n")
		}
	}
	return b.String()
}
