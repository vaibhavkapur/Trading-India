package config

import (
	"fmt"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"trading-india/trading-terminal/internal/domain"
)

// Config holds validated runtime settings for the terminal BFF and CLI.
type Config struct {
	TradingMode          domain.ExecutionMode
	Addr                 string
	AuthToken            string
	HMACSecret           string
	StoreDriver          string // memory | file | postgres
	StorePath            string
	DatabaseURL          string
	FixedNow             *time.Time
	FreshThreshold       time.Duration
	StaleThreshold       time.Duration
	ApprovalTTL          time.Duration
	RateLimitPerMin      int
	AllowedOrigins       []string
	UpstoxSandboxEnabled bool
	UpstoxSandboxBaseURL string
	UpstoxHostAllowlist  []string
}

// DefaultConfig returns safe, offline-first fixture defaults.
func DefaultConfig() Config {
	t, _ := time.Parse(time.RFC3339, "2026-11-27T04:45:00Z")
	return Config{
		TradingMode:          domain.ModeFixture,
		Addr:                 "127.0.0.1:8086",
		AuthToken:            "local-dev-session-token",
		HMACSecret:           "local-dev-approval-seal-key",
		StoreDriver:          "memory",
		StorePath:            "./build/state.jsonl",
		FixedNow:             &t,
		FreshThreshold:       5 * time.Second,
		StaleThreshold:       30 * time.Second,
		ApprovalTTL:          120 * time.Second,
		RateLimitPerMin:      120,
		AllowedOrigins:       []string{"http://127.0.0.1:8086", "http://localhost:8086"},
		UpstoxSandboxEnabled: false,
		UpstoxSandboxBaseURL: "https://api-sandbox.upstox.com/v2",
		UpstoxHostAllowlist:  []string{"api-sandbox.upstox.com"},
	}
}

// LoadFromEnv loads configuration from process environment variables and validates fail-closed invariants.
func LoadFromEnv() (Config, error) {
	cfg := DefaultConfig()

	if v := strings.TrimSpace(os.Getenv("TRADING_MODE")); v != "" {
		m, derr := domain.ParseExecutionMode(v)
		if derr != nil {
			return cfg, fmt.Errorf("invalid TRADING_MODE: %w", derr)
		}
		cfg.TradingMode = m
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_ADDR")); v != "" {
		cfg.Addr = v
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_AUTH_TOKEN")); v != "" {
		cfg.AuthToken = v
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_HMAC_SECRET")); v != "" {
		cfg.HMACSecret = v
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_STORE_DRIVER")); v != "" {
		cfg.StoreDriver = strings.ToLower(v)
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_STORE_PATH")); v != "" {
		cfg.StorePath = v
	}
	if v := strings.TrimSpace(os.Getenv("DATABASE_URL")); v != "" {
		cfg.DatabaseURL = v
	}
	if v, ok := os.LookupEnv("TERMINAL_FIXED_NOW"); ok {
		v = strings.TrimSpace(v)
		if v == "" || strings.EqualFold(v, "live") || strings.EqualFold(v, "now") {
			cfg.FixedNow = nil
		} else {
			parsed, err := time.Parse(time.RFC3339, v)
			if err != nil {
				return cfg, fmt.Errorf("invalid TERMINAL_FIXED_NOW (want RFC3339): %w", err)
			}
			cfg.FixedNow = &parsed
		}
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_FRESH_MS")); v != "" {
		ms, err := strconv.Atoi(v)
		if err != nil || ms <= 0 {
			return cfg, fmt.Errorf("invalid TERMINAL_FRESH_MS: %q", v)
		}
		cfg.FreshThreshold = time.Duration(ms) * time.Millisecond
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_STALE_MS")); v != "" {
		ms, err := strconv.Atoi(v)
		if err != nil || ms <= 0 {
			return cfg, fmt.Errorf("invalid TERMINAL_STALE_MS: %q", v)
		}
		cfg.StaleThreshold = time.Duration(ms) * time.Millisecond
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_APPROVAL_TTL_SECONDS")); v != "" {
		sec, err := strconv.Atoi(v)
		if err != nil || sec <= 0 {
			return cfg, fmt.Errorf("invalid TERMINAL_APPROVAL_TTL_SECONDS: %q", v)
		}
		cfg.ApprovalTTL = time.Duration(sec) * time.Second
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_RATE_LIMIT_PER_MIN")); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil || n <= 0 {
			return cfg, fmt.Errorf("invalid TERMINAL_RATE_LIMIT_PER_MIN: %q", v)
		}
		cfg.RateLimitPerMin = n
	}
	if v := strings.TrimSpace(os.Getenv("TERMINAL_ALLOWED_ORIGINS")); v != "" {
		cfg.AllowedOrigins = splitCSV(v)
	}
	if v := strings.TrimSpace(os.Getenv("UPSTOX_SANDBOX_ENABLED")); v != "" {
		cfg.UpstoxSandboxEnabled = strings.EqualFold(v, "true") || v == "1"
	}
	if v := strings.TrimSpace(os.Getenv("UPSTOX_SANDBOX_BASE_URL")); v != "" {
		cfg.UpstoxSandboxBaseURL = v
	}
	if v := strings.TrimSpace(os.Getenv("UPSTOX_SANDBOX_HOST_ALLOWLIST")); v != "" {
		cfg.UpstoxHostAllowlist = splitCSV(v)
	}

	if err := cfg.Validate(); err != nil {
		return cfg, err
	}
	return cfg, nil
}

// Validate enforces fail-closed security, mode, and host-allowlist invariants.
func (c Config) Validate() error {
	if c.TradingMode == domain.ModeLive {
		return domain.NewError(domain.ErrLiveWriteUnavailable, "live execution mode is prohibited in this portfolio")
	}
	if len(c.AuthToken) < 12 {
		return domain.NewFieldError(domain.ErrInvalidInput, "TERMINAL_AUTH_TOKEN", "auth token must be at least 12 characters")
	}
	if len(c.HMACSecret) < 12 {
		return domain.NewFieldError(domain.ErrInvalidInput, "TERMINAL_HMAC_SECRET", "HMAC secret must be at least 12 characters")
	}
	if c.FreshThreshold > c.StaleThreshold {
		return domain.NewFieldError(domain.ErrInvalidInput, "TERMINAL_FRESH_MS", "fresh threshold cannot exceed stale threshold")
	}
	switch c.StoreDriver {
	case "memory", "file", "postgres":
	default:
		return domain.NewFieldError(domain.ErrInvalidInput, "TERMINAL_STORE_DRIVER", "must be memory, file, or postgres")
	}
	if c.StoreDriver == "postgres" && strings.TrimSpace(c.DatabaseURL) == "" {
		return domain.NewFieldError(domain.ErrInvalidInput, "DATABASE_URL", "required when TERMINAL_STORE_DRIVER=postgres")
	}
	if c.UpstoxSandboxEnabled {
		u, err := url.Parse(c.UpstoxSandboxBaseURL)
		if err != nil || u.Scheme != "https" || u.Host == "" {
			return domain.NewFieldError(domain.ErrInvalidInput, "UPSTOX_SANDBOX_BASE_URL", "must be a valid https sandbox URL")
		}
		allowed := false
		for _, h := range c.UpstoxHostAllowlist {
			if strings.EqualFold(strings.TrimSpace(h), u.Hostname()) {
				allowed = true
				break
			}
		}
		if !allowed {
			return domain.NewFieldError(domain.ErrLiveWriteUnavailable, "UPSTOX_SANDBOX_BASE_URL", "host is not in UPSTOX_SANDBOX_HOST_ALLOWLIST")
		}
		// Hard guard: never permit production Upstox host even if misconfigured in allowlist.
		if strings.EqualFold(u.Hostname(), "api.upstox.com") || strings.EqualFold(u.Hostname(), "api-hft.upstox.com") {
			return domain.NewFieldError(domain.ErrLiveWriteUnavailable, "UPSTOX_SANDBOX_BASE_URL", "production Upstox host is permanently blocked")
		}
	}
	return nil
}

func splitCSV(raw string) []string {
	parts := strings.Split(raw, ",")
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		if t := strings.TrimSpace(p); t != "" {
			out = append(out, t)
		}
	}
	return out
}
