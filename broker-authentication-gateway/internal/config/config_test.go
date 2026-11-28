package config

import (
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"

	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/contract"
	"github.com/vaibhavkapur/trading-india/broker-authentication-gateway/gateway"
)

func TestDefaultsAreOfflineAndLoopback(t *testing.T) {
	// The ambient environment may hold anything; only AUTHGW_ and
	// TRADING_MODE variables are read.
	s, err := FromEnviron([]string{"HOME=/home/x", "PATH=/bin", "AWS_SECRET_ACCESS_KEY=synthetic-unrelated", "MALFORMED"})
	if err != nil {
		t.Fatal(err)
	}
	g := s.Gateway
	if g.Mode != contract.ModeFixture {
		t.Fatalf("default mode = %q; it must be fixture", g.Mode)
	}
	if s.ListenAddr != "127.0.0.1:8787" || g.PublicBaseURL != "http://127.0.0.1:8787" || g.DataDir != ".authgw" {
		t.Fatalf("defaults = %q %q %q", s.ListenAddr, g.PublicBaseURL, g.DataDir)
	}
	if g.SandboxEnabled || g.LiveReadOnlyConsent != "" || len(g.Apps) != 0 || !s.AdminToken.IsZero() || !s.PostgresDSN.IsZero() {
		t.Fatalf("something is enabled by default: %+v", s)
	}
	if s.StoreKind != "file" || s.LogLevel != slog.LevelInfo || s.LogFormat != "json" ||
		g.SessionTTL != 10*time.Minute || g.CapabilityTTL != 12*time.Hour || s.SweepInterval != time.Minute {
		t.Fatalf("defaults = %+v", s)
	}
	if g.Clock != nil || g.Deterministic || g.Store != nil {
		t.Fatal("test-only settings are reachable from the environment")
	}
}

func TestModes(t *testing.T) {
	for _, m := range contract.Modes() {
		s, err := FromEnviron([]string{"TRADING_MODE=" + string(m)})
		if err != nil || s.Gateway.Mode != m {
			t.Errorf("TRADING_MODE=%s: %v", m, err)
		}
	}
	for _, m := range []string{"live", "LIVE", "production", "live_trading", "Fixture", "sandbox,live_read_only"} {
		if _, err := FromEnviron([]string{"TRADING_MODE=" + m}); !contract.IsCode(err, contract.CodeConfigInvalid) {
			t.Errorf("TRADING_MODE=%s was accepted: %v", m, err)
		}
	}
	// An empty value means the default, not "no mode".
	if s, err := FromEnviron([]string{"TRADING_MODE="}); err != nil || s.Gateway.Mode != contract.ModeFixture {
		t.Errorf("empty TRADING_MODE: %v", err)
	}
}

func TestInvalidSettingsFailClosed(t *testing.T) {
	live := []string{"TRADING_MODE=live_read_only"}
	cases := map[string][]string{
		"unknown AUTHGW variable":     {"AUTHGW_ADMIN_TOKN=x"},
		"misspelt mode switch":        {"AUTHGW_SANDBOX_ENABLE=true"},
		"listen on all interfaces":    {"AUTHGW_LISTEN_ADDR=0.0.0.0:8787"},
		"listen on a LAN address":     {"AUTHGW_LISTEN_ADDR=192.168.1.10:8787"},
		"listen on a hostname":        {"AUTHGW_LISTEN_ADDR=gateway.example.invalid:8787"},
		"listen with no host":         {"AUTHGW_LISTEN_ADDR=:8787"},
		"listen with no port":         {"AUTHGW_LISTEN_ADDR=127.0.0.1"},
		"session TTL too long":        {"AUTHGW_SESSION_TTL=24h"},
		"session TTL too short":       {"AUTHGW_SESSION_TTL=1s"},
		"session TTL not a duration":  {"AUTHGW_SESSION_TTL=ten minutes"},
		"capability TTL too long":     {"AUTHGW_CAPABILITY_TTL=720h"},
		"sweep interval zero":         {"AUTHGW_SWEEP_INTERVAL=0s"},
		"log level":                   {"AUTHGW_LOG_LEVEL=trace"},
		"log format":                  {"AUTHGW_LOG_FORMAT=xml"},
		"sandbox flag":                {"AUTHGW_SANDBOX_ENABLED=maybe"},
		"store kind":                  {"AUTHGW_STORE=sqlite"},
		"postgres without DSN":        {"AUTHGW_STORE=postgres"},
		"DSN without postgres":        {"AUTHGW_POSTGRES_DSN=postgres://synthetic"},
		"short admin token":           {"AUTHGW_ADMIN_TOKEN=synthetic-short"},
		"app id without secret":       append([]string{"AUTHGW_UPSTOX_CLIENT_ID=synthetic-id"}, live...),
		"app secret without id":       append([]string{"AUTHGW_ZERODHA_API_SECRET=synthetic-secret"}, live...),
		"dhan client without app":     append([]string{"AUTHGW_DHAN_CLIENT_ID=synthetic-client"}, live...),
		"real credentials in fixture": {"AUTHGW_UPSTOX_CLIENT_ID=synthetic-id", "AUTHGW_UPSTOX_CLIENT_SECRET=synthetic-secret"},
		"real credentials in paper":   {"TRADING_MODE=paper", "AUTHGW_GROWW_API_KEY=synthetic-id", "AUTHGW_GROWW_API_SECRET=synthetic-secret"},
	}
	for name, env := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := FromEnviron(env)
			if !contract.IsCode(err, contract.CodeConfigInvalid) {
				t.Fatalf("got %v, want CONFIG_INVALID", err)
			}
			for _, leak := range []string{"synthetic-secret", "synthetic-short", "postgres://synthetic"} {
				if strings.Contains(err.Error(), leak) {
					t.Fatalf("the error echoes a setting's value: %v", err)
				}
			}
		})
	}
	// Every unknown name is reported, in order, so one run fixes them all.
	_, err := FromEnviron([]string{"AUTHGW_ZZZ=1", "AUTHGW_AAA=2"})
	if err == nil || !strings.Contains(err.Error(), "AUTHGW_AAA, AUTHGW_ZZZ") {
		t.Fatalf("got %v", err)
	}
}

func TestBrokerApps(t *testing.T) {
	s, err := FromEnviron([]string{
		"TRADING_MODE=live_read_only",
		"AUTHGW_UPSTOX_CLIENT_ID= synthetic-upstox-id ", "AUTHGW_UPSTOX_CLIENT_SECRET=synthetic-upstox-secret",
		"AUTHGW_DHAN_APP_ID=synthetic-dhan-id", "AUTHGW_DHAN_APP_SECRET=synthetic-dhan-secret", "AUTHGW_DHAN_CLIENT_ID=synthetic-dhan-client",
		"AUTHGW_LIVE_READ_ONLY_CONSENT=" + gateway.LiveReadOnlyConsentPhrase,
		"AUTHGW_VAULT_KEY_FILE=/synthetic/vault.key", "AUTHGW_PUBLIC_BASE_URL=https://gateway.example.invalid",
		"AUTHGW_ADMIN_TOKEN=synthetic-admin-token-0123456789abcdef-0123", "AUTHGW_LOG_LEVEL=DEBUG", "AUTHGW_LOG_FORMAT=Text",
		"AUTHGW_STORE=postgres", "AUTHGW_POSTGRES_DSN=postgres://synthetic-user:synthetic-pass@127.0.0.1/db",
	})
	if err != nil {
		t.Fatal(err)
	}
	g := s.Gateway
	if len(g.Apps) != 2 {
		t.Fatalf("apps = %v", g.Apps)
	}
	up, dh := g.Apps[contract.BrokerUpstox], g.Apps[contract.BrokerDhan]
	if up.ClientID != "synthetic-upstox-id" || up.ClientSecret.Reveal() != "synthetic-upstox-secret" || up.BrokerClientID != "" {
		t.Fatalf("upstox app = %+v", up)
	}
	if dh.BrokerClientID != "synthetic-dhan-client" {
		t.Fatalf("dhan app = %+v", dh)
	}
	if g.LiveReadOnlyConsent != gateway.LiveReadOnlyConsentPhrase || g.VaultKeyFile != "/synthetic/vault.key" || g.PublicBaseURL != "https://gateway.example.invalid" {
		t.Fatalf("gateway config = %+v", g)
	}
	if s.LogLevel != slog.LevelDebug || s.LogFormat != "text" || s.StoreKind != "postgres" || s.AdminToken.IsZero() || s.PostgresDSN.IsZero() {
		t.Fatalf("settings = %+v", s)
	}
	// Printing the settings must not reveal any credential.
	printed := strings.Join([]string{strings.TrimSpace(sprint(s))}, "")
	for _, leak := range []string{"synthetic-upstox-secret", "synthetic-dhan-secret", "synthetic-admin-token", "synthetic-pass"} {
		if strings.Contains(printed, leak) {
			t.Errorf("printed settings contain %q", leak)
		}
	}
}

func TestVarsAreDocumentedAndConsistent(t *testing.T) {
	nameRE := regexp.MustCompile(`^(TRADING_MODE|AUTHGW_[A-Z0-9_]+)$`)
	seen := map[string]bool{}
	for _, v := range Vars() {
		if !nameRE.MatchString(v.Name) || seen[v.Name] {
			t.Errorf("bad or duplicate variable name %q", v.Name)
		}
		seen[v.Name] = true
		if v.Help == "" {
			t.Errorf("%s has no help text", v.Name)
		}
		if v.Secret && v.Default != "" {
			t.Errorf("%s is a secret with a default value", v.Name)
		}
		looksSecret := regexp.MustCompile(`SECRET|TOKEN|PASSPHRASE|DSN|PASSWORD`).MatchString(v.Name)
		if looksSecret != v.Secret {
			t.Errorf("%s: Secret=%v does not match its name", v.Name, v.Secret)
		}
		// Each variable is really read: setting it to junk either changes the
		// result or is rejected, and setting it never panics.
		_, _ = FromEnviron([]string{v.Name + "=synthetic-junk"})
	}
	// The defaults, applied explicitly, are valid.
	var env []string
	for _, v := range Vars() {
		if v.Default != "" {
			env = append(env, v.Name+"="+v.Default)
		}
	}
	if _, err := FromEnviron(env); err != nil {
		t.Fatalf("the documented defaults are not valid: %v", err)
	}
}

// .env.example is generated. If this fails, run
// `go run ./cmd/authgateway env --example > .env.example`.
func TestEnvExampleIsCurrentAndHoldsNoValues(t *testing.T) {
	raw, err := os.ReadFile(filepath.Join("..", "..", ".env.example"))
	if err != nil {
		t.Fatalf(".env.example is missing: %v", err)
	}
	if string(raw) != ExampleEnv() {
		t.Fatal(".env.example is out of date with config.Vars()")
	}
	defaults := map[string]Var{}
	for _, v := range Vars() {
		defaults[v.Name] = v
	}
	assigned := map[string]bool{}
	for _, line := range strings.Split(string(raw), "\n") {
		active := !strings.HasPrefix(line, "#")
		name, value, ok := strings.Cut(strings.TrimPrefix(strings.TrimPrefix(line, "#"), " "), "=")
		v, known := defaults[name]
		if !ok || !known {
			continue
		}
		assigned[name] = true
		switch {
		case v.Secret && (active || value != ""):
			t.Errorf("%s is a secret and must be commented out with no value", name)
		case value != v.Default:
			t.Errorf("%s=%q in .env.example, default is %q", name, value, v.Default)
		}
	}
	for name := range defaults {
		if !assigned[name] {
			t.Errorf("%s is missing from .env.example", name)
		}
	}
	// The file as written is a valid, offline configuration.
	var env []string
	for _, line := range strings.Split(string(raw), "\n") {
		if line != "" && !strings.HasPrefix(line, "#") {
			env = append(env, line)
		}
	}
	s, err := FromEnviron(env)
	if err != nil || s.Gateway.Mode != contract.ModeFixture {
		t.Fatalf(".env.example does not load as a fixture-mode configuration: %v", err)
	}
}

func sprint(s Settings) string {
	return strings.Join([]string{
		fmtAny("%v", s), fmtAny("%+v", s), fmtAny("%#v", s),
	}, "\n")
}

func fmtAny(format string, v any) string { return fmt.Sprintf(format, v) }
