package adapters

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"trading-india/paper-trading-platform/internal/domain"
)

// ProviderCapabilities declares explicit read-only vs unsupported write boundaries.
type ProviderCapabilities struct {
	Provider       string   `json:"provider"`
	Mode           string   `json:"mode"`
	ReadQuotes     bool     `json:"read_quotes"`
	OrderPlacement bool     `json:"order_placement"` // ALWAYS false in paper trading platform
	OrderModify    bool     `json:"order_modify"`    // ALWAYS false
	OrderCancel    bool     `json:"order_cancel"`    // ALWAYS false
	FundsTransfer  bool     `json:"funds_transfer"`  // ALWAYS false
	AllowedHosts   []string `json:"allowed_hosts,omitempty"`
}

// QuoteFeed produces normalized Quotes from either synthetic fixtures or an opt-in read-only endpoint.
type QuoteFeed interface {
	Name() string
	Capabilities() ProviderCapabilities
	FetchQuotes(ctx context.Context) ([]domain.Quote, error)
}

// FixtureQuoteFeed serves deterministic offline quotes without network dependencies.
type FixtureQuoteFeed struct {
	name   string
	quotes []domain.Quote
}

func NewFixtureQuoteFeed(name string, quotes []domain.Quote) *FixtureQuoteFeed {
	cp := make([]domain.Quote, len(quotes))
	copy(cp, quotes)
	return &FixtureQuoteFeed{name: name, quotes: cp}
}

func (f *FixtureQuoteFeed) Name() string { return f.name }

func (f *FixtureQuoteFeed) Capabilities() ProviderCapabilities {
	return ProviderCapabilities{
		Provider:       f.name,
		Mode:           string(domain.ModeFixture),
		ReadQuotes:     true,
		OrderPlacement: false,
		OrderModify:    false,
		OrderCancel:    false,
		FundsTransfer:  false,
	}
}

func (f *FixtureQuoteFeed) FetchQuotes(_ context.Context) ([]domain.Quote, error) {
	out := make([]domain.Quote, len(f.quotes))
	copy(out, f.quotes)
	return out, nil
}

// ReadOnlyHTTPConfig configures the optional live_read_only HTTP quote poller.
type ReadOnlyHTTPConfig struct {
	ProviderName string
	Mode         domain.TradingMode
	EndpointURL  string
	AllowedHosts []string
	Timeout      time.Duration
	MaxRetries   int
	Client       *http.Client // optional injection for tests
}

// ReadOnlyHTTPQuoteFeed polls a permitted read-only JSON quote endpoint with host allowlist,
// strict GET-only transport enforcement, timeouts, and bounded retries.
type ReadOnlyHTTPQuoteFeed struct {
	cfg    ReadOnlyHTTPConfig
	client *http.Client
	parsed *url.URL
}

func NewReadOnlyHTTPQuoteFeed(cfg ReadOnlyHTTPConfig) (*ReadOnlyHTTPQuoteFeed, error) {
	if cfg.Mode != domain.ModeLiveReadOnly {
		return nil, domain.NewError(domain.ErrCodePermissionDenied,
			"ReadOnlyHTTPQuoteFeed requires TRADING_MODE=live_read_only",
			map[string]string{"mode": string(cfg.Mode)})
	}
	if strings.TrimSpace(cfg.EndpointURL) == "" {
		return nil, domain.NewError(domain.ErrCodeInvalidInput, "endpoint URL is required for read-only quote feed", nil)
	}
	u, err := url.Parse(cfg.EndpointURL)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Host == "" {
		return nil, domain.NewError(domain.ErrCodeInvalidInput, "invalid read-only quote feed URL", nil)
	}

	hostAllowed := false
	reqHost := strings.ToLower(u.Hostname())
	for _, ah := range cfg.AllowedHosts {
		if strings.ToLower(strings.TrimSpace(ah)) == reqHost {
			hostAllowed = true
			break
		}
	}
	if !hostAllowed {
		return nil, domain.NewError(domain.ErrCodePermissionDenied,
			fmt.Sprintf("host %q is not in PTP_READONLY_ALLOWED_HOSTS allowlist", reqHost),
			map[string]string{"host": reqHost})
	}

	if cfg.Timeout <= 0 {
		cfg.Timeout = 2 * time.Second
	}
	if cfg.MaxRetries < 0 {
		cfg.MaxRetries = 0
	}
	if cfg.MaxRetries > 3 {
		cfg.MaxRetries = 3
	}
	if cfg.ProviderName == "" {
		cfg.ProviderName = "readonly_http"
	}

	client := cfg.Client
	if client == nil {
		client = &http.Client{Timeout: cfg.Timeout}
	}
	return &ReadOnlyHTTPQuoteFeed{cfg: cfg, client: client, parsed: u}, nil
}

func (r *ReadOnlyHTTPQuoteFeed) Name() string { return r.cfg.ProviderName }

func (r *ReadOnlyHTTPQuoteFeed) Capabilities() ProviderCapabilities {
	return ProviderCapabilities{
		Provider:       r.cfg.ProviderName,
		Mode:           string(r.cfg.Mode),
		ReadQuotes:     true,
		OrderPlacement: false,
		OrderModify:    false,
		OrderCancel:    false,
		FundsTransfer:  false,
		AllowedHosts:   append([]string(nil), r.cfg.AllowedHosts...),
	}
}

// PlaceOrder is explicitly blocked at the adapter boundary to prevent any live order leakage.
func (r *ReadOnlyHTTPQuoteFeed) PlaceOrder(_ context.Context, _ domain.OrderRequest) error {
	return domain.NewError(domain.ErrCodeMissingCapability,
		"live order placement is strictly unsupported and disabled in paper-trading-platform",
		map[string]string{"provider": r.cfg.ProviderName})
}

// FetchQuotes performs bounded-retry GET-only quote reads with explicit timeout and status checks.
func (r *ReadOnlyHTTPQuoteFeed) FetchQuotes(ctx context.Context) ([]domain.Quote, error) {
	var lastErr error
	attempts := r.cfg.MaxRetries + 1
	for attempt := 0; attempt < attempts; attempt++ {
		reqCtx, cancel := context.WithTimeout(ctx, r.cfg.Timeout)
		req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, r.parsed.String(), nil)
		if err != nil {
			cancel()
			return nil, domain.NewError(domain.ErrCodeInvalidInput, "failed to construct GET request", nil)
		}
		req.Header.Set("Accept", "application/json")
		req.Header.Set("User-Agent", "paper-trading-platform/v1-readonly")

		resp, err := r.client.Do(req)
		if err != nil {
			cancel()
			lastErr = domain.NewError(domain.ErrCodeUnavailableSource, "read-only quote source request failed", map[string]string{"provider": r.cfg.ProviderName})
			continue
		}

		body, readErr := io.ReadAll(io.LimitReader(resp.Body, 2<<20))
		resp.Body.Close()
		cancel()

		if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden {
			return nil, domain.NewError(domain.ErrCodePermissionDenied,
				fmt.Sprintf("read-only quote source denied access (HTTP %d); check read-only entitlement", resp.StatusCode),
				map[string]string{"status": fmt.Sprintf("%d", resp.StatusCode)})
		}
		if resp.StatusCode >= 500 {
			lastErr = domain.NewError(domain.ErrCodeUnavailableSource,
				fmt.Sprintf("read-only quote source returned HTTP %d", resp.StatusCode),
				map[string]string{"status": fmt.Sprintf("%d", resp.StatusCode)})
			continue
		}
		if resp.StatusCode != http.StatusOK || readErr != nil {
			return nil, domain.NewError(domain.ErrCodeUnavailableSource,
				fmt.Sprintf("unexpected response from read-only quote source (HTTP %d)", resp.StatusCode),
				map[string]string{"status": fmt.Sprintf("%d", resp.StatusCode)})
		}

		var payload struct {
			Quotes []domain.Quote `json:"quotes"`
		}
		if err := json.Unmarshal(body, &payload); err != nil {
			return nil, domain.NewError(domain.ErrCodeInvalidInput, "malformed JSON from read-only quote source", nil)
		}
		ingestNow := time.Now().UTC()
		for i := range payload.Quotes {
			if payload.Quotes[i].IngestedAtUTC.IsZero() {
				payload.Quotes[i].IngestedAtUTC = ingestNow
			}
			payload.Quotes[i].Mode = r.cfg.Mode
			if err := payload.Quotes[i].Validate(); err != nil {
				return nil, err
			}
		}
		return payload.Quotes, nil
	}
	return nil, lastErr
}
