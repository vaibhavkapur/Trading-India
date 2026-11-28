package contract_test

import (
	"context"
	"path/filepath"
	"testing"

	"trading-india/smart-order-router/internal/adapters/fixture"
	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/gateway"
	"trading-india/smart-order-router/internal/router"
	"trading-india/smart-order-router/internal/store"
)

func fixturesPath() string {
	return filepath.Join("..", "..", "fixtures")
}

func TestFixtureContractsAndSchemaCompatibility(t *testing.T) {
	snap, err := fixture.LoadSnapshot(fixturesPath())
	if err != nil {
		t.Fatalf("LoadSnapshot failed: %v", err)
	}
	if len(snap.Accounts) != 4 {
		t.Fatalf("expected 4 broker accounts, got %d", len(snap.Accounts))
	}
	if snap.EntityRateLimit == nil || snap.EntityRateLimit.MaxOrdersPerWindow <= 0 {
		t.Fatalf("expected valid entity rate limit in fixtures")
	}
	corpus, err := fixture.LoadCorpus(fixturesPath())
	if err != nil {
		t.Fatalf("LoadCorpus failed: %v", err)
	}
	if len(corpus.Orders) < 5 {
		t.Fatalf("expected at least 5 corpus orders, got %d", len(corpus.Orders))
	}
}

func TestUnsupportedCapabilitiesRejectedExplicitly(t *testing.T) {
	snap, err := fixture.LoadSnapshot(fixturesPath())
	if err != nil {
		t.Fatalf("LoadSnapshot failed: %v", err)
	}
	eng := router.NewEngine()

	// 1. FO_OPT order: Groww account only supports EQ_CASH/NSE/LIMIT -> must be explicitly rejected with ERR_MISSING_CAPABILITY
	foReq := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "contract-fo-001",
		CorrelationID: "corr-contract-fo",
		ClientOrderID: "cid-contract-fo",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "NIFTY26NOV24500CE",
			Segment:       domain.SegmentFOOpt,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       75,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          75,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductNRML,
		LimitPricePaise:   domain.Int64Ptr(18300),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
		PolicyID:          "balanced_v1",
	}
	dec := eng.Route(context.Background(), foReq, snap)
	if dec.Status != domain.StatusRouted {
		t.Fatalf("expected F&O order to route on eligible brokers, got %s (%s)", dec.Status, dec.ErrorCode)
	}
	growwRejected := false
	for _, ed := range dec.EligibilityDecisions {
		if ed.Broker == "groww" && !ed.Eligible {
			for _, code := range ed.RejectionCodes {
				if code == domain.ErrMissingCapability {
					growwRejected = true
				}
			}
		}
	}
	if !growwRejected {
		t.Fatalf("expected groww to be explicitly rejected with ERR_MISSING_CAPABILITY for FO_OPT/NRML")
	}

	// 2. Sandbox mode: only Upstox has documented sandbox support in fixtures; Zerodha/Dhan/Groww must reject with ERR_UNSUPPORTED_MODE
	sandboxReq := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "contract-sbx-001",
		CorrelationID: "corr-contract-sbx",
		ClientOrderID: "cid-contract-sbx",
		ExecutionMode: domain.ModeSandbox,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          10,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
		PolicyID:          "balanced_v1",
	}
	sbxDec := eng.Route(context.Background(), sandboxReq, snap)
	if sbxDec.Status != domain.StatusRouted || sbxDec.SelectedRoute.Broker != "upstox" {
		t.Fatalf("expected sandbox order to route only to upstox, got status=%s route=%+v", sbxDec.Status, sbxDec.SelectedRoute)
	}
	if len(sbxDec.RankedCandidates) != 1 {
		t.Fatalf("expected exactly 1 sandbox-capable candidate, got %d", len(sbxDec.RankedCandidates))
	}
}

func TestLiveReadOnlyBlocksOrderDispatch(t *testing.T) {
	snap, err := fixture.LoadSnapshot(fixturesPath())
	if err != nil {
		t.Fatalf("LoadSnapshot failed: %v", err)
	}
	eng := router.NewEngine()
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "contract-ro-001",
		CorrelationID: "corr-contract-ro",
		ClientOrderID: "cid-contract-ro",
		ExecutionMode: domain.ModeLiveReadOnly,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          10,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
		PolicyID:          "balanced_v1",
	}
	dec := eng.Route(context.Background(), req, snap)
	if dec.Status != domain.StatusRouted {
		t.Fatalf("read-only route proposal should succeed, got %s", dec.Status)
	}
	st, _ := store.NewFileJournalStore("")
	gw := gateway.NewPaperGateway(st)
	rep := gw.Execute(context.Background(), dec)
	if rep.ErrorCode != domain.ErrPermissionDenied || rep.FinalState != domain.DispatchRejectedPreSubmit {
		t.Fatalf("live_read_only dispatch must fail closed with ERR_PERMISSION_DENIED, got state=%s code=%s", rep.FinalState, rep.ErrorCode)
	}
}
