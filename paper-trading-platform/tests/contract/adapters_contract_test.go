package contract_test

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"sync/atomic"
	"testing"
	"time"

	"trading-india/paper-trading-platform/internal/adapters"
	"trading-india/paper-trading-platform/internal/domain"
	"trading-india/paper-trading-platform/internal/store"
)

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestFixtureFeedCapabilitiesContract(t *testing.T) {
	feed := adapters.NewFixtureQuoteFeed("synthetic_v1", nil)
	caps := feed.Capabilities()
	if !caps.ReadQuotes || caps.OrderPlacement || caps.OrderModify || caps.OrderCancel || caps.FundsTransfer {
		t.Fatalf("unexpected fixture capabilities (all write caps must be false): %+v", caps)
	}
}

func TestReadOnlyHTTPQuoteFeedBoundaries(t *testing.T) {
	// 1. Disallowed in fixture mode
	_, err := adapters.NewReadOnlyHTTPQuoteFeed(adapters.ReadOnlyHTTPConfig{
		Mode:         domain.ModeFixture,
		EndpointURL:  "http://127.0.0.1:9999/quotes",
		AllowedHosts: []string{"127.0.0.1"},
	})
	if !domain.IsCode(err, domain.ErrCodePermissionDenied) {
		t.Fatalf("expected PERMISSION_DENIED when mode != live_read_only, got %v", err)
	}

	// 2. Host allowlist enforcement
	_, err = adapters.NewReadOnlyHTTPQuoteFeed(adapters.ReadOnlyHTTPConfig{
		Mode:         domain.ModeLiveReadOnly,
		EndpointURL:  "https://untrusted.example.com/quotes",
		AllowedHosts: []string{"127.0.0.1"},
	})
	if !domain.IsCode(err, domain.ErrCodePermissionDenied) {
		t.Fatalf("expected PERMISSION_DENIED for non-allowlisted host, got %v", err)
	}

	// 3. In-memory HTTP transport simulating transient 500 -> bounded retry -> 200 OK
	var calls atomic.Int32
	now := time.Date(2026, 11, 27, 4, 0, 0, 0, time.UTC)
	mockClient := &http.Client{
		Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
			if r.Method != http.MethodGet {
				t.Errorf("read-only adapter sent non-GET method: %s", r.Method)
			}
			if calls.Add(1) == 1 {
				return &http.Response{
					StatusCode: http.StatusInternalServerError,
					Body:       io.NopCloser(bytes.NewReader(nil)),
					Header:     make(http.Header),
				}, nil
			}
			body, _ := json.Marshal(map[string]any{
				"quotes": []domain.Quote{
					{
						SchemaVersion: domain.SchemaQuote,
						ID:            "RO-Q1",
						Source:        "mock_readonly",
						InstrumentID:  "NSE:CASH:SYNTH_ALPHA",
						EffectiveDate: "2026-11-27",
						ObservedAtUTC: now,
						IngestedAtUTC: now,
						BidPaise:      domain.PtrPaise(100_000),
						AskPaise:      domain.PtrPaise(100_050),
						LastPaise:     domain.PtrPaise(100_000),
						BidSize:       domain.PtrInt64(50),
						AskSize:       domain.PtrInt64(50),
					},
				},
			})
			return &http.Response{
				StatusCode: http.StatusOK,
				Body:       io.NopCloser(bytes.NewReader(body)),
				Header:     http.Header{"Content-Type": []string{"application/json"}},
			}, nil
		}),
	}

	feed, err := adapters.NewReadOnlyHTTPQuoteFeed(adapters.ReadOnlyHTTPConfig{
		ProviderName: "mock_readonly",
		Mode:         domain.ModeLiveReadOnly,
		EndpointURL:  "http://127.0.0.1:18080/quotes",
		AllowedHosts: []string{"127.0.0.1"},
		Timeout:      2 * time.Second,
		MaxRetries:   2,
		Client:       mockClient,
	})
	if err != nil {
		t.Fatalf("NewReadOnlyHTTPQuoteFeed failed: %v", err)
	}

	// Explicit unsupported write capability
	if err := feed.PlaceOrder(context.Background(), domain.OrderRequest{}); !domain.IsCode(err, domain.ErrCodeMissingCapability) {
		t.Fatalf("expected MISSING_CAPABILITY on PlaceOrder, got %v", err)
	}

	quotes, err := feed.FetchQuotes(context.Background())
	if err != nil {
		t.Fatalf("FetchQuotes failed after retry: %v", err)
	}
	if len(quotes) != 1 || quotes[0].ID != "RO-Q1" || calls.Load() != 2 {
		t.Fatalf("unexpected retry result: quotes=%d calls=%d", len(quotes), calls.Load())
	}

	// 4. Unauthorized endpoint returns PERMISSION_DENIED without silent fallback
	denyClient := &http.Client{
		Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
			return &http.Response{
				StatusCode: http.StatusForbidden,
				Body:       io.NopCloser(bytes.NewReader(nil)),
				Header:     make(http.Header),
			}, nil
		}),
	}
	denyFeed, err := adapters.NewReadOnlyHTTPQuoteFeed(adapters.ReadOnlyHTTPConfig{
		Mode:         domain.ModeLiveReadOnly,
		EndpointURL:  "http://127.0.0.1:18080/quotes",
		AllowedHosts: []string{"127.0.0.1"},
		Client:       denyClient,
	})
	if err != nil {
		t.Fatalf("construct denyFeed failed: %v", err)
	}
	if _, err := denyFeed.FetchQuotes(context.Background()); !domain.IsCode(err, domain.ErrCodePermissionDenied) {
		t.Fatalf("expected PERMISSION_DENIED on HTTP 403, got %v", err)
	}
}

func TestPostgresBoundaryReturnsMissingCapability(t *testing.T) {
	_, err := store.NewPostgresAdapterBoundary("postgres://paper@127.0.0.1:5432/paper")
	if !domain.IsCode(err, domain.ErrCodeMissingCapability) {
		t.Fatalf("expected MISSING_CAPABILITY for offline Postgres stub, got %v", err)
	}
}
