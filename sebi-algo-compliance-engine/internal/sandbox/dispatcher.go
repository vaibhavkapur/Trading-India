// Package sandbox implements M4 sandbox-only and offline paper enforcement.
// It strictly enforces host allowlists, refuses unsupported broker sandboxes,
// blocks live_read_only writes, and NEVER retries ambiguous order writes blindly.
package sandbox

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"slices"
	"strings"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/redact"
)

// AllowedSandboxHosts defines the strict allowlist of documented broker sandbox hosts.
// Production hosts are intentionally absent and will always be rejected.
var AllowedSandboxHosts = []string{
	"api-sandbox.upstox.com",
}

// Config configures the sandbox dispatcher. Network dispatch is disabled by default
// so CI and demos always run deterministically offline.
type Config struct {
	NetworkEnabled      bool
	UpstoxSandboxBase   string
	UpstoxSandboxToken  string // never logged
	HTTPTimeout         time.Duration
	AllowedSandboxHosts []string
}

// Dispatcher handles approved order dispatch in fixture, paper, or sandbox mode.
type Dispatcher struct {
	cfg    Config
	client *http.Client
}

// NewDispatcher validates configuration and returns a safe Dispatcher.
func NewDispatcher(cfg Config) (*Dispatcher, error) {
	if cfg.HTTPTimeout <= 0 {
		cfg.HTTPTimeout = 5 * time.Second
	}
	if len(cfg.AllowedSandboxHosts) == 0 {
		cfg.AllowedSandboxHosts = append([]string(nil), AllowedSandboxHosts...)
	}
	if cfg.UpstoxSandboxBase == "" {
		cfg.UpstoxSandboxBase = "https://api-sandbox.upstox.com"
	}
	if err := validateSandboxURL(cfg.UpstoxSandboxBase, cfg.AllowedSandboxHosts); err != nil {
		return nil, err
	}
	return &Dispatcher{
		cfg: cfg,
		client: &http.Client{
			Timeout: cfg.HTTPTimeout,
		},
	}, nil
}

// Dispatch forwards a compliance-approved OrderContext to the mode-appropriate
// non-live boundary. Ambiguous write failures are never blindly retried.
func (d *Dispatcher) Dispatch(ctx context.Context, order domain.OrderContext, now time.Time) domain.SandboxDispatchResult {
	switch order.Mode {
	case domain.ModeLiveReadOnly:
		return domain.SandboxDispatchResult{
			Attempted:    false,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "write_blocker",
			ErrorCode:    domain.CodeWriteBlockedInMode,
			Message:      "order writes are strictly blocked in live_read_only mode",
			DispatchedAt: now.UTC(),
		}

	case domain.ModeFixture:
		return domain.SandboxDispatchResult{
			Attempted:      true,
			Accepted:       true,
			Mode:           order.Mode,
			Broker:         order.Broker,
			AdapterName:    "offline_fixture_simulator",
			SandboxOrderID: domain.StableID("fixord", order.ID, string(order.Broker), string(order.Action)),
			Message:        "simulated in offline fixture mode (not a live or exchange order)",
			DispatchedAt:   now.UTC(),
		}

	case domain.ModePaper:
		return domain.SandboxDispatchResult{
			Attempted:      true,
			Accepted:       true,
			Mode:           order.Mode,
			Broker:         order.Broker,
			AdapterName:    "offline_paper_simulator",
			SandboxOrderID: domain.StableID("papord", order.ID, string(order.Broker), string(order.Action)),
			Message:        "simulated in offline paper mode (paper orders are not actual exchange orders)",
			DispatchedAt:   now.UTC(),
		}

	case domain.ModeSandbox:
		if order.Broker != domain.BrokerUpstox {
			return domain.SandboxDispatchResult{
				Attempted:    false,
				Accepted:     false,
				Mode:         order.Mode,
				Broker:       order.Broker,
				AdapterName:  "sandbox_guard",
				ErrorCode:    domain.CodeSandboxUnsupported,
				Message:      fmt.Sprintf("broker %q has no documented public order sandbox configured; refusing to fall back to production host", order.Broker),
				DispatchedAt: now.UTC(),
			}
		}
		if !d.cfg.NetworkEnabled {
			return domain.SandboxDispatchResult{
				Attempted:      true,
				Accepted:       true,
				Mode:           order.Mode,
				Broker:         order.Broker,
				AdapterName:    "upstox_sandbox_offline_mock",
				SandboxOrderID: domain.StableID("sbxupx", order.ID, string(order.Action)),
				Message:        "dispatched to offline Upstox sandbox mock (live network opt-in disabled)",
				DispatchedAt:   now.UTC(),
			}
		}
		return d.dispatchUpstoxSandboxHTTP(ctx, order, now)

	default:
		return domain.SandboxDispatchResult{
			Attempted:    false,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "mode_guard",
			ErrorCode:    domain.CodeWriteBlockedInMode,
			Message:      fmt.Sprintf("unsupported execution mode %q", order.Mode),
			DispatchedAt: now.UTC(),
		}
	}
}

func (d *Dispatcher) dispatchUpstoxSandboxHTTP(ctx context.Context, order domain.OrderContext, now time.Time) domain.SandboxDispatchResult {
	if err := validateSandboxURL(d.cfg.UpstoxSandboxBase, d.cfg.AllowedSandboxHosts); err != nil {
		return domain.SandboxDispatchResult{
			Attempted:    false,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "upstox_sandbox_http",
			ErrorCode:    domain.CodePermissionDenied,
			Message:      err.Error(),
			DispatchedAt: now.UTC(),
		}
	}
	if strings.TrimSpace(d.cfg.UpstoxSandboxToken) == "" {
		return domain.SandboxDispatchResult{
			Attempted:    false,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "upstox_sandbox_http",
			ErrorCode:    domain.CodeAuthInvalid,
			Message:      "Upstox sandbox token not configured; failing closed",
			DispatchedAt: now.UTC(),
		}
	}

	var method, endpoint string
	switch order.Action {
	case domain.ActionPlace:
		method = http.MethodPost
		endpoint = "/v2/order/place"
	case domain.ActionModify:
		method = http.MethodPut
		endpoint = "/v2/order/modify"
	case domain.ActionCancel:
		method = http.MethodDelete
		endpoint = "/v2/order/cancel"
	default:
		return domain.SandboxDispatchResult{
			Attempted:    false,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "upstox_sandbox_http",
			ErrorCode:    domain.CodeInvalidInput,
			Message:      fmt.Sprintf("unsupported order action %q", order.Action),
			DispatchedAt: now.UTC(),
		}
	}

	payload := map[string]any{
		"quantity":         order.Quantity,
		"product":          string(order.Product),
		"validity":         "DAY",
		"order_type":       string(order.OrderType),
		"instrument_token": order.InstrumentID,
		"tag":              order.AlgoTag,
	}
	if order.PricePaise != nil {
		payload["price"] = order.PricePaise.FormatINR()
	}
	bodyBytes, err := json.Marshal(payload)
	if err != nil {
		return domain.SandboxDispatchResult{
			Attempted:    false,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "upstox_sandbox_http",
			ErrorCode:    domain.CodeInvalidInput,
			Message:      "failed to marshal sandbox order payload",
			DispatchedAt: now.UTC(),
		}
	}

	// Single bounded attempt ONLY — never blindly retry an ambiguous order write!
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(d.cfg.UpstoxSandboxBase, "/")+endpoint, bytes.NewReader(bodyBytes))
	if err != nil {
		return domain.SandboxDispatchResult{
			Attempted:    false,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "upstox_sandbox_http",
			ErrorCode:    domain.CodeInvalidInput,
			Message:      "failed to build sandbox HTTP request",
			DispatchedAt: now.UTC(),
		}
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Authorization", "Bearer "+d.cfg.UpstoxSandboxToken)
	req.Header.Set("X-Correlation-ID", order.CorrelationID)

	resp, err := d.client.Do(req)
	if err != nil {
		return domain.SandboxDispatchResult{
			Attempted:    true,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "upstox_sandbox_http",
			ErrorCode:    domain.CodeSourceUnavailable,
			Message:      redact.Text("sandbox write error (not retried to avoid duplicate order): " + err.Error()),
			DispatchedAt: now.UTC(),
		}
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return domain.SandboxDispatchResult{
			Attempted:    true,
			Accepted:     false,
			Mode:         order.Mode,
			Broker:       order.Broker,
			AdapterName:  "upstox_sandbox_http",
			ErrorCode:    domain.CodeSourceUnavailable,
			Message:      fmt.Sprintf("Upstox sandbox returned HTTP %d (not retried)", resp.StatusCode),
			DispatchedAt: now.UTC(),
		}
	}

	return domain.SandboxDispatchResult{
		Attempted:      true,
		Accepted:       true,
		Mode:           order.Mode,
		Broker:         order.Broker,
		AdapterName:    "upstox_sandbox_http",
		SandboxOrderID: domain.StableID("sbxhttp", order.ID, order.CorrelationID),
		Message:        fmt.Sprintf("Upstox sandbox accepted %s (HTTP %d)", order.Action, resp.StatusCode),
		DispatchedAt:   now.UTC(),
	}
}

func validateSandboxURL(rawURL string, allowlist []string) error {
	u, err := url.Parse(rawURL)
	if err != nil {
		return domain.FieldError(domain.CodeInvalidInput, "sandbox_base_url", "invalid URL %q", rawURL)
	}
	if u.Scheme != "https" {
		return domain.FieldError(domain.CodePermissionDenied, "sandbox_base_url", "sandbox URL must use https")
	}
	host := strings.ToLower(u.Hostname())
	if !slices.Contains(allowlist, host) {
		return domain.FieldError(domain.CodePermissionDenied, "sandbox_base_url", "host %q is not on the approved sandbox allowlist", host)
	}
	return nil
}
