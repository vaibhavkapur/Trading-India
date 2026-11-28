package adapters

import (
	"context"
	"fmt"
	"net/url"
	"strings"
	"sync/atomic"

	"trading-india/trading-terminal/internal/domain"
)

// PaperAndSandboxExecutor handles fixture, paper, and opt-in Upstox sandbox order dispatches.
// Live execution is permanently prohibited and fails closed with ErrLiveWriteUnavailable.
type PaperAndSandboxExecutor struct {
	upstoxSandboxEnabled bool
	upstoxSandboxBaseURL string
	hostAllowlist        []string
	seq                  atomic.Int64
}

func NewPaperAndSandboxExecutor(upstoxSandboxEnabled bool, baseURL string, allowlist []string) *PaperAndSandboxExecutor {
	return &PaperAndSandboxExecutor{
		upstoxSandboxEnabled: upstoxSandboxEnabled,
		upstoxSandboxBaseURL: baseURL,
		hostAllowlist:        append([]string(nil), allowlist...),
	}
}

func (e *PaperAndSandboxExecutor) Submit(ctx context.Context, account domain.Account, receipt domain.ApprovalReceipt, correlationID string) (OrderDispatchResult, error) {
	if err := ctx.Err(); err != nil {
		return OrderDispatchResult{}, err
	}

	mode := receipt.ExecutionMode
	if mode == domain.ModeLive || mode == domain.ModeLiveReadOnly {
		return OrderDispatchResult{}, domain.NewError(
			domain.ErrLiveWriteUnavailable,
			"live broker write execution is disabled; only fixture, paper, and documented sandbox modes are permitted",
		)
	}

	seq := e.seq.Add(1)

	switch mode {
	case domain.ModeFixture, domain.ModePaper:
		ref := fmt.Sprintf("PAPER-%s-%06d", strings.ToUpper(account.Broker), seq)
		status := domain.OrderAcknowledged
		var filled int64
		var avg *int64
		if receipt.ImmutableTerms.OrderType == "MARKET" {
			status = domain.OrderFilled
			filled = receipt.ImmutableTerms.Quantity
			avg = domain.Int64Ptr(receipt.ReferencePricePaise)
		}
		return OrderDispatchResult{
			Status:            status,
			FilledQuantity:    filled,
			AvgFillPricePaise: avg,
			BrokerOrderRef:    ref,
			Provenance: domain.Provenance{
				Source:   "order-management-system/paper-executor",
				FeedMode: string(mode),
				Sequence: seq,
			},
		}, nil

	case domain.ModeSandbox:
		if !account.SandboxSupported || !strings.EqualFold(account.Broker, "upstox") {
			return OrderDispatchResult{}, domain.NewError(
				domain.ErrUnsupportedCapability,
				fmt.Sprintf("broker %q has no documented order sandbox in this terminal; use fixture or paper mode", account.Broker),
			)
		}
		if !e.upstoxSandboxEnabled {
			return OrderDispatchResult{}, domain.NewError(
				domain.ErrUnsupportedCapability,
				"Upstox sandbox execution requires explicit UPSTOX_SANDBOX_ENABLED=true opt-in",
			)
		}
		if err := e.validateSandboxHost(); err != nil {
			return OrderDispatchResult{}, err
		}
		// Offline sandbox simulation matching documented Upstox sandbox place endpoint.
		// No live HTTP request is issued in offline/fixture runtime.
		endpoint := strings.TrimRight(e.upstoxSandboxBaseURL, "/") + "/order/place"
		ref := fmt.Sprintf("UPSTOX-SBX-%06d", seq)
		return OrderDispatchResult{
			Status:          domain.OrderAcknowledged,
			FilledQuantity:  0,
			BrokerOrderRef:  ref,
			SandboxEndpoint: endpoint,
			Provenance: domain.Provenance{
				Source:   "upstox-sandbox-adapter/offline-sim",
				FeedMode: "sandbox",
				Sequence: seq,
			},
		}, nil

	default:
		return OrderDispatchResult{}, domain.NewFieldError(domain.ErrInvalidInput, "execution_mode", "unrecognized execution mode")
	}
}

func (e *PaperAndSandboxExecutor) Cancel(ctx context.Context, account domain.Account, order domain.OrderBlotterEntry, correlationID string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	if order.ExecutionMode == domain.ModeLive || order.ExecutionMode == domain.ModeLiveReadOnly {
		return domain.NewError(domain.ErrLiveWriteUnavailable, "live broker cancellation is unavailable")
	}
	if order.ExecutionMode == domain.ModeSandbox {
		if !account.SandboxSupported || !strings.EqualFold(account.Broker, "upstox") || !e.upstoxSandboxEnabled {
			return domain.NewError(domain.ErrUnsupportedCapability, "sandbox cancellation unavailable for this broker")
		}
		if err := e.validateSandboxHost(); err != nil {
			return err
		}
	}
	return nil
}

func (e *PaperAndSandboxExecutor) validateSandboxHost() error {
	u, err := url.Parse(e.upstoxSandboxBaseURL)
	if err != nil || u.Scheme != "https" || u.Hostname() == "" {
		return domain.NewError(domain.ErrLiveWriteUnavailable, "invalid sandbox base URL")
	}
	host := strings.ToLower(u.Hostname())
	if host == "api.upstox.com" || host == "api-hft.upstox.com" {
		return domain.NewError(domain.ErrLiveWriteUnavailable, "production Upstox host is permanently blocked")
	}
	for _, allowed := range e.hostAllowlist {
		if strings.EqualFold(strings.TrimSpace(allowed), host) {
			return nil
		}
	}
	return domain.NewError(domain.ErrLiveWriteUnavailable, "sandbox host is not in allowlist")
}
