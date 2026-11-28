package adapters

import (
	"context"
	"time"

	"trading-india/trading-terminal/internal/domain"
)

// MarketDataProvider serves normalized instruments, watchlists, quotes, and exchange calendar data.
type MarketDataProvider interface {
	ListInstruments(ctx context.Context) ([]domain.Instrument, error)
	GetInstrument(ctx context.Context, instrumentID string) (domain.Instrument, error)
	MaxOrderQuantity() int64
	GetWatchlist(ctx context.Context, accountID string) (domain.Watchlist, error)
	GetQuote(ctx context.Context, instrumentID string) (domain.QuoteView, error)
	ListQuotes(ctx context.Context, instrumentIDs []string) ([]domain.QuoteView, error)
	FeeSchedule(ctx context.Context) (domain.FeeSchedule, error)
	Holidays(ctx context.Context) (map[string]bool, error)
}

// PortfolioProvider serves linked accounts and normalized account-scoped holdings/positions/margins.
type PortfolioProvider interface {
	ListAccounts(ctx context.Context) ([]domain.Account, error)
	GetAccount(ctx context.Context, accountID string) (domain.Account, error)
	GetPortfolio(ctx context.Context, accountID string) (domain.PortfolioView, error)
}

// OrderDispatchResult is returned by an OrderExecutor on a paper/fixture/sandbox submission.
type OrderDispatchResult struct {
	Status            domain.OrderStatus
	FilledQuantity    int64
	AvgFillPricePaise *int64
	BrokerOrderRef    string
	SandboxEndpoint   string
	Provenance        domain.Provenance
}

// OrderExecutor submits and cancels paper/fixture/sandbox orders. Live writes are never implemented.
type OrderExecutor interface {
	Submit(ctx context.Context, account domain.Account, receipt domain.ApprovalReceipt, correlationID string) (OrderDispatchResult, error)
	Cancel(ctx context.Context, account domain.Account, order domain.OrderBlotterEntry, correlationID string) error
}

// RetrySafeRead executes a read-only adapter operation with bounded retries and context deadlines.
// Never use this for order writes or mutations.
func RetrySafeRead[T any](ctx context.Context, maxAttempts int, backoff time.Duration, fn func(context.Context) (T, error)) (T, error) {
	var zero T
	if maxAttempts < 1 {
		maxAttempts = 1
	}
	var lastErr error
	for attempt := 0; attempt < maxAttempts; attempt++ {
		res, err := fn(ctx)
		if err == nil {
			return res, nil
		}
		lastErr = err
		if ctx.Err() != nil {
			return zero, ctx.Err()
		}
		if derr, ok := err.(*domain.DomainError); ok {
			// Do not retry deterministic client/contract errors.
			if derr.Code != domain.ErrSourceUnavailable {
				return zero, derr
			}
		}
		if attempt < maxAttempts-1 && backoff > 0 {
			timer := time.NewTimer(backoff)
			select {
			case <-ctx.Done():
				timer.Stop()
				return zero, ctx.Err()
			case <-timer.C:
			}
		}
	}
	return zero, lastErr
}
