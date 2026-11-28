package adapters

import (
	"context"
	"fmt"
	"net/url"
	"strings"
	"time"

	"trading-india/trade-settlement-reconciliation/internal/domain"
)

// CapabilityMatrixDate records when broker capabilities were last verified against public docs.
const CapabilityMatrixDate = "2026-11-28"

// BrokerCapability describes documented read-only capabilities and explicit denials for a broker.
type BrokerCapability struct {
	Broker               string                 `json:"broker"`
	VerifiedDate         string                 `json:"verified_date"`
	SupportedModes       []domain.ExecutionMode `json:"supported_modes"`
	SupportedSegments    []domain.Segment       `json:"supported_segments"`
	ReadOnlyTrades       bool                   `json:"read_only_trades"`
	ReadOnlyContractNote bool                   `json:"read_only_contract_note"`
	ReadOnlyCashLedger   bool                   `json:"read_only_cash_ledger"`
	SandboxAvailable     bool                   `json:"sandbox_available"`
	AllowedHosts         []string               `json:"allowed_hosts"`
	WriteToolsBlocked    bool                   `json:"write_tools_blocked"`
	Notes                string                 `json:"notes"`
}

// DefaultCapabilityMatrix returns the dated read-only capability matrix for Indian brokers.
// No account entitlements are assumed; write/order/payout tools are denied at the transport boundary.
func DefaultCapabilityMatrix() map[string]BrokerCapability {
	return map[string]BrokerCapability{
		"ZERODHA": {
			Broker:               "ZERODHA",
			VerifiedDate:         CapabilityMatrixDate,
			SupportedModes:       []domain.ExecutionMode{domain.ModeFixture, domain.ModeLiveReadOnly},
			SupportedSegments:    []domain.Segment{domain.SegmentEQ, domain.SegmentT2T, domain.SegmentFO},
			ReadOnlyTrades:       true,
			ReadOnlyContractNote: true, // via offline CSV/PDF export
			ReadOnlyCashLedger:   true, // via offline CSV export
			SandboxAvailable:     false,
			AllowedHosts:         []string{"api.kite.trade"},
			WriteToolsBlocked:    true,
			Notes:                "Kite Connect / Kite MCP read-only; no public order sandbox assumed; statements imported offline.",
		},
		"UPSTOX": {
			Broker:               "UPSTOX",
			VerifiedDate:         CapabilityMatrixDate,
			SupportedModes:       []domain.ExecutionMode{domain.ModeFixture, domain.ModeSandbox, domain.ModeLiveReadOnly},
			SupportedSegments:    []domain.Segment{domain.SegmentEQ, domain.SegmentT2T, domain.SegmentFO},
			ReadOnlyTrades:       true,
			ReadOnlyContractNote: true,
			ReadOnlyCashLedger:   true,
			SandboxAvailable:     true,
			AllowedHosts:         []string{"api-sandbox.upstox.com", "api.upstox.com"},
			WriteToolsBlocked:    true,
			Notes:                "Upstox has documented sandbox endpoints and read-only MCP; reconciliation strictly read-only.",
		},
		"GROWW": {
			Broker:               "GROWW",
			VerifiedDate:         CapabilityMatrixDate,
			SupportedModes:       []domain.ExecutionMode{domain.ModeFixture},
			SupportedSegments:    []domain.Segment{domain.SegmentEQ},
			ReadOnlyTrades:       true,
			ReadOnlyContractNote: true,
			ReadOnlyCashLedger:   false,
			SandboxAvailable:     false,
			AllowedHosts:         []string{"api.groww.in"},
			WriteToolsBlocked:    true,
			Notes:                "Groww MCP includes write tools which are explicitly blocked at transport boundary.",
		},
		"DHAN": {
			Broker:               "DHAN",
			VerifiedDate:         CapabilityMatrixDate,
			SupportedModes:       []domain.ExecutionMode{domain.ModeFixture, domain.ModeLiveReadOnly},
			SupportedSegments:    []domain.Segment{domain.SegmentEQ, domain.SegmentFO},
			ReadOnlyTrades:       true,
			ReadOnlyContractNote: true,
			ReadOnlyCashLedger:   true,
			SandboxAvailable:     false,
			AllowedHosts:         []string{"api.dhan.co"},
			WriteToolsBlocked:    true,
			Notes:                "DhanHQ MCP includes write tools which are explicitly blocked at transport boundary.",
		},
	}
}

// GuardConfig configures the read-only adapter boundary (timeouts, bounded retries, mode).
type GuardConfig struct {
	Mode             domain.ExecutionMode
	MaxSafeReadRetry int
	ReadTimeout      time.Duration
	CapabilityMatrix map[string]BrokerCapability
	AllowLiveNetwork bool
	CredentialsValid bool
}

// AdapterGuard enforces fail-closed capability checks, host allowlists, write denials,
// and bounded retries for safe reads.
type AdapterGuard struct {
	cfg GuardConfig
}

// NewAdapterGuard creates an AdapterGuard with safe offline defaults.
func NewAdapterGuard(cfg GuardConfig) *AdapterGuard {
	if cfg.Mode == "" {
		cfg.Mode = domain.ModeFixture
	}
	if cfg.MaxSafeReadRetry <= 0 {
		cfg.MaxSafeReadRetry = 2
	}
	if cfg.ReadTimeout <= 0 {
		cfg.ReadTimeout = 5 * time.Second
	}
	if cfg.CapabilityMatrix == nil {
		cfg.CapabilityMatrix = DefaultCapabilityMatrix()
	}
	return &AdapterGuard{cfg: cfg}
}

// CheckWriteAction always fails closed: reconciliation never places orders, balancing trades,
// or fund withdrawals/payouts.
func (g *AdapterGuard) CheckWriteAction(action string) error {
	return domain.NewError(
		domain.ErrUnsafeWriteBlocked,
		fmt.Sprintf("write action %q is permanently blocked: reconciliation engine is strictly read-only and never emits balancing trades or order writes", action),
	)
}

// CheckReadCapability verifies broker support, mode compatibility, segment capability,
// credentials (for non-fixture modes), and host allowlist.
func (g *AdapterGuard) CheckReadCapability(broker string, segment domain.Segment, endpoint string, resource string) error {
	if err := domain.ValidateExecutionMode(g.cfg.Mode); err != nil {
		return err
	}
	capInfo, ok := g.cfg.CapabilityMatrix[strings.ToUpper(broker)]
	if !ok {
		return domain.NewFieldError(domain.ErrUnsupportedCapability, "broker", fmt.Sprintf("unknown broker %q", broker))
	}

	modeOK := false
	for _, m := range capInfo.SupportedModes {
		if m == g.cfg.Mode {
			modeOK = true
			break
		}
	}
	if !modeOK {
		return domain.NewFieldError(domain.ErrUnsupportedCapability, "execution_mode",
			fmt.Sprintf("broker %s does not support mode %q (verified %s); refusing silent fallback to production", capInfo.Broker, g.cfg.Mode, capInfo.VerifiedDate))
	}

	segOK := false
	for _, s := range capInfo.SupportedSegments {
		if s == segment {
			segOK = true
			break
		}
	}
	if !segOK {
		return domain.NewFieldError(domain.ErrUnsupportedCapability, "segment",
			fmt.Sprintf("broker %s does not support segment %q", capInfo.Broker, segment))
	}

	switch strings.ToLower(resource) {
	case "trades":
		if !capInfo.ReadOnlyTrades {
			return domain.NewError(domain.ErrUnsupportedCapability, fmt.Sprintf("broker %s does not expose read-only trades", capInfo.Broker))
		}
	case "contract_notes":
		if !capInfo.ReadOnlyContractNote {
			return domain.NewError(domain.ErrUnsupportedCapability, fmt.Sprintf("broker %s does not expose contract notes", capInfo.Broker))
		}
	case "cash_ledger":
		if !capInfo.ReadOnlyCashLedger {
			return domain.NewError(domain.ErrUnsupportedCapability, fmt.Sprintf("broker %s does not support cash ledger reads", capInfo.Broker))
		}
	default:
		return domain.NewFieldError(domain.ErrUnsupportedCapability, "resource", fmt.Sprintf("unsupported read resource %q", resource))
	}

	// Non-fixture modes require explicit credentials & allowlisted host.
	if g.cfg.Mode == domain.ModeLiveReadOnly || g.cfg.Mode == domain.ModeSandbox {
		if !g.cfg.CredentialsValid {
			return domain.NewError(domain.ErrPermissionDenied, "invalid or missing read-only credentials; failing closed")
		}
		if !g.cfg.AllowLiveNetwork {
			return domain.NewError(domain.ErrPermissionDenied, "network reads are disabled by configuration; run in fixture mode or explicitly opt in")
		}
		if endpoint != "" {
			u, err := url.Parse(endpoint)
			if err != nil || u.Scheme != "https" {
				return domain.NewFieldError(domain.ErrPermissionDenied, "endpoint", "endpoint must use HTTPS")
			}
			hostOK := false
			for _, h := range capInfo.AllowedHosts {
				if strings.EqualFold(u.Hostname(), h) {
					hostOK = true
					break
				}
			}
			if !hostOK {
				return domain.NewFieldError(domain.ErrPermissionDenied, "endpoint", fmt.Sprintf("host %q is not in allowlist for %s", u.Hostname(), capInfo.Broker))
			}
		}
	}
	return nil
}

// SafeReadWithRetry executes a safe, idempotent read operation with timeout and bounded retries.
func (g *AdapterGuard) SafeReadWithRetry(ctx context.Context, fn func(context.Context) error) error {
	var lastErr error
	attempts := g.cfg.MaxSafeReadRetry + 1
	for attempt := 0; attempt < attempts; attempt++ {
		if ctx.Err() != nil {
			return domain.NewError(domain.ErrSourceUnavailable, ctx.Err().Error())
		}
		callCtx, cancel := context.WithTimeout(ctx, g.cfg.ReadTimeout)
		err := fn(callCtx)
		cancel()
		if err == nil {
			return nil
		}
		lastErr = err
		// Only retry retryable source-unavailable errors.
		if !domain.HasCode(err, domain.ErrSourceUnavailable) {
			return err
		}
	}
	return lastErr
}
