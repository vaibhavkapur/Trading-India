package adapters

import (
	"fmt"
	"strings"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
)

// CapabilityStatus records whether an adapter/integration is implemented, opt-in, or unsupported.
type CapabilityStatus struct {
	Name        string   `json:"name"`
	Category    string   `json:"category"`
	Implemented bool     `json:"implemented"`
	DefaultMode string   `json:"default_mode"`
	AllowedHost []string `json:"allowed_hosts,omitempty"`
	Notes       string   `json:"notes"`
}

// CapabilityMatrix returns the dated capability table (verified 2026-11-28) for this engine.
func CapabilityMatrix() []CapabilityStatus {
	return []CapabilityStatus{
		{
			Name:        "jsonl_segment_store",
			Category:    "storage",
			Implemented: true,
			DefaultMode: "fixture",
			Notes:       "Immutable JSONL with SHA-256 hash chain and ReplayManifest verification",
		},
		{
			Name:        "trec_bin_segment_store",
			Category:    "storage",
			Implemented: true,
			DefaultMode: "fixture",
			Notes:       "Compact binary TREC v1 with per-frame CRC32 and segment SHA-256 verification",
		},
		{
			Name:        "mda_v1_fixture_adapter",
			Category:    "ingestion",
			Implemented: true,
			DefaultMode: "fixture",
			Notes:       "Offline adapter for mda.market_event/v1 and mda.instrument_map/v1 contracts",
		},
		{
			Name:        "parquet_arrow_export",
			Category:    "storage",
			Implemented: false,
			DefaultMode: "disabled",
			Notes:       "Planned optional adapter; offline zero-dependency MVP returns UNSUPPORTED_CAPABILITY",
		},
		{
			Name:        "clickhouse_sink",
			Category:    "storage",
			Implemented: false,
			DefaultMode: "disabled",
			AllowedHost: []string{"127.0.0.1", "localhost"},
			Notes:       "Planned optional local sink; fail-closed unless explicitly enabled and implemented",
		},
		{
			Name:        "broker_live_capture",
			Category:    "capture",
			Implemented: false,
			DefaultMode: "disabled",
			AllowedHost: []string{"api.kite.trade", "api.upstox.com", "api.dhan.co", "api.groww.in"},
			Notes:       "Excluded from offline MVP; requires explicit data rights, entitlement, and live_read_only mode",
		},
	}
}

// ExternalAdapterConfig captures explicit configuration for optional credentialed/networked adapters.
type ExternalAdapterConfig struct {
	Mode               domain.ExecutionMode
	AdapterName        string
	EndpointHost       string
	AllowPrivate       bool
	EntitlementGranted bool
	Timeout            time.Duration
	MaxReadRetries     int
	WriteRequested     bool
}

// ValidateExternalAdapter fails closed on unsupported capabilities, missing permissions,
// non-allowlisted hosts, excessive retries, invalid timeouts, or forbidden write attempts.
func ValidateExternalAdapter(cfg ExternalAdapterConfig) error {
	if !domain.ValidExecutionMode(cfg.Mode) {
		return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("invalid execution mode %q", cfg.Mode))
	}
	if cfg.WriteRequested {
		return domain.NewError(domain.ErrPermissionDenied, "broker or external order/write actions are permanently blocked at adapter boundary")
	}
	if cfg.Timeout <= 0 || cfg.Timeout > 30*time.Second {
		return domain.NewError(domain.ErrInvalidInput, "adapter timeout must be within (0s, 30s]")
	}
	if cfg.MaxReadRetries < 0 || cfg.MaxReadRetries > 3 {
		return domain.NewError(domain.ErrInvalidInput, "adapter safe-read retries must be bounded within [0, 3]")
	}
	var capEntry *CapabilityStatus
	for _, c := range CapabilityMatrix() {
		if c.Name == cfg.AdapterName {
			copyC := c
			capEntry = &copyC
			break
		}
	}
	if capEntry == nil {
		return domain.NewError(domain.ErrUnsupportedCapability, fmt.Sprintf("unknown adapter %q", cfg.AdapterName))
	}
	if len(capEntry.AllowedHost) > 0 {
		host := strings.ToLower(strings.TrimSpace(cfg.EndpointHost))
		allowed := false
		for _, h := range capEntry.AllowedHost {
			if host == h {
				allowed = true
				break
			}
		}
		if !allowed {
			return domain.NewError(domain.ErrPermissionDenied, fmt.Sprintf("host %q not in allowlist for %s", host, cfg.AdapterName))
		}
	}
	if !capEntry.Implemented {
		return domain.NewError(domain.ErrUnsupportedCapability, fmt.Sprintf("adapter %q is not enabled in offline MVP", cfg.AdapterName))
	}
	if cfg.Mode != domain.ModeFixture && !cfg.EntitlementGranted {
		return domain.NewError(domain.ErrPermissionDenied, "non-fixture mode requires explicit entitlement confirmation")
	}
	return nil
}
