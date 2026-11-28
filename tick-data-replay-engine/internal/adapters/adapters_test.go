package adapters

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
)

func TestContractMDAFixtureIngestion(t *testing.T) {
	regPath := filepath.Join("..", "..", "fixtures", "v1", "instrument-registry.json")
	reg, err := LoadInstrumentRegistry(regPath)
	if err != nil {
		t.Fatalf("LoadInstrumentRegistry: %v", err)
	}

	mdaPath := filepath.Join("..", "..", "fixtures", "v1", "mda-events.json")
	raw, err := os.ReadFile(mdaPath)
	if err != nil {
		t.Fatalf("read mda fixture: %v", err)
	}
	var mdaEvents []MDAEvent
	if err := json.Unmarshal(raw, &mdaEvents); err != nil {
		t.Fatalf("unmarshal mda fixture: %v", err)
	}
	if len(mdaEvents) < 2 {
		t.Fatalf("expected at least 2 MDA fixture events")
	}

	prov := domain.Provenance{
		DataRights: domain.RightsSynthetic,
		Synthetic:  true,
		CaptureID:  "contract_mda_v1",
	}

	ev1, err := ConvertMDAEvent(mdaEvents[0], 1, &reg, prov)
	if err != nil {
		t.Fatalf("ConvertMDAEvent[0]: %v", err)
	}
	if ev1.Kind != domain.KindDepth || ev1.EventTS == nil || ev1.SourceSeq == nil || *ev1.SourceSeq != 1001 {
		t.Fatalf("unexpected converted depth event: %+v", ev1)
	}

	// Second MDA event has null exchange_ts, sequence, bid, ask — must remain nil!
	ev2, err := ConvertMDAEvent(mdaEvents[1], 2, &reg, prov)
	if err != nil {
		t.Fatalf("ConvertMDAEvent[1]: %v", err)
	}
	if ev2.EventTS != nil || ev2.SourceSeq != nil || ev2.Payload.BidPaise != nil || ev2.Payload.AskPaise != nil {
		t.Fatalf("missing fields were coerced instead of preserved as nil: %+v", ev2)
	}

	// Out-of-effective-date mapping must fail validation.
	expired := mdaEvents[0]
	expired.EffectiveDate = "2026-12-15"
	if _, err := ConvertMDAEvent(expired, 3, &reg, prov); domain.CodeOf(err) != domain.ErrInvalidInput {
		t.Fatalf("expected INVALID_INPUT for expired effective date, got %v", err)
	}
}

func TestContractUnsupportedCapabilitiesFailClosed(t *testing.T) {
	cases := []struct {
		name     string
		cfg      ExternalAdapterConfig
		wantCode domain.ErrorCode
	}{
		{
			name: "parquet_export_unimplemented",
			cfg: ExternalAdapterConfig{
				Mode:           domain.ModeFixture,
				AdapterName:    "parquet_arrow_export",
				Timeout:        5 * time.Second,
				MaxReadRetries: 1,
			},
			wantCode: domain.ErrUnsupportedCapability,
		},
		{
			name: "clickhouse_unimplemented",
			cfg: ExternalAdapterConfig{
				Mode:           domain.ModeFixture,
				AdapterName:    "clickhouse_sink",
				EndpointHost:   "localhost",
				Timeout:        5 * time.Second,
				MaxReadRetries: 1,
			},
			wantCode: domain.ErrUnsupportedCapability,
		},
		{
			name: "broker_write_blocked",
			cfg: ExternalAdapterConfig{
				Mode:           domain.ModeSandbox,
				AdapterName:    "broker_live_capture",
				EndpointHost:   "api.upstox.com",
				Timeout:        5 * time.Second,
				MaxReadRetries: 1,
				WriteRequested: true,
			},
			wantCode: domain.ErrPermissionDenied,
		},
		{
			name: "non_allowlisted_host_blocked",
			cfg: ExternalAdapterConfig{
				Mode:           domain.ModeLiveReadOnly,
				AdapterName:    "broker_live_capture",
				EndpointHost:   "evil.invalid",
				Timeout:        5 * time.Second,
				MaxReadRetries: 1,
			},
			wantCode: domain.ErrPermissionDenied,
		},
		{
			name: "unbounded_retries_rejected",
			cfg: ExternalAdapterConfig{
				Mode:           domain.ModeFixture,
				AdapterName:    "jsonl_segment_store",
				Timeout:        5 * time.Second,
				MaxReadRetries: 10,
			},
			wantCode: domain.ErrInvalidInput,
		},
		{
			name: "jsonl_fixture_allowed",
			cfg: ExternalAdapterConfig{
				Mode:           domain.ModeFixture,
				AdapterName:    "jsonl_segment_store",
				Timeout:        5 * time.Second,
				MaxReadRetries: 1,
			},
			wantCode: "",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			err := ValidateExternalAdapter(tc.cfg)
			if tc.wantCode == "" {
				if err != nil {
					t.Fatalf("unexpected error: %v", err)
				}
				return
			}
			if domain.CodeOf(err) != tc.wantCode {
				t.Fatalf("got code %q (%v), want %q", domain.CodeOf(err), err, tc.wantCode)
			}
		})
	}
}
