package integration_test

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"trading-india/smart-order-router/internal/adapters/fixture"
	"trading-india/smart-order-router/internal/api"
	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/gateway"
	"trading-india/smart-order-router/internal/observability"
	"trading-india/smart-order-router/internal/replay"
	"trading-india/smart-order-router/internal/router"
	"trading-india/smart-order-router/internal/store"
)

func fixturesDir() string {
	return filepath.Join("..", "..", "fixtures")
}

func TestRestartRecoveryPreservesAmbiguousAckLock(t *testing.T) {
	snap, err := fixture.LoadSnapshot(fixturesDir())
	if err != nil {
		t.Fatalf("LoadSnapshot failed: %v", err)
	}
	journalPath := filepath.Join(t.TempDir(), "journal.jsonl")

	// First process lifecycle: route + dispatch -> ambiguous ack -> persisted on disk
	st1, err := store.NewFileJournalStore(journalPath)
	if err != nil {
		t.Fatalf("NewFileJournalStore(1) failed: %v", err)
	}
	eng := router.NewEngine()
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "int-restart-001",
		CorrelationID: "corr-int-restart",
		ClientOrderID: "cid-int-restart-001",
		ExecutionMode: domain.ModePaper,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          15,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
	}
	dec := eng.Route(context.Background(), req, snap)
	gw1 := gateway.NewPaperGateway(st1)
	gw1.SetBrokerOutcome(dec.SelectedRoute.Broker, gateway.OutcomeAmbiguousAck)
	rep1 := gw1.Execute(context.Background(), dec)
	if !rep1.AmbiguousLocked {
		t.Fatalf("expected ambiguous lock on first run")
	}

	// Simulated restart: open a brand new FileJournalStore + PaperGateway pointing to the same journal file
	st2, err := store.NewFileJournalStore(journalPath)
	if err != nil {
		t.Fatalf("NewFileJournalStore(2) failed: %v", err)
	}
	gw2 := gateway.NewPaperGateway(st2)
	repAfterRestart := gw2.Execute(context.Background(), dec)
	if repAfterRestart.ErrorCode != domain.ErrAmbiguousAckNoReroute || len(repAfterRestart.Attempts) != 0 {
		t.Fatalf("after restart, ambiguous lock must still block reroute: got code=%s attempts=%d",
			repAfterRestart.ErrorCode, len(repAfterRestart.Attempts))
	}

	// Explicit reconciliation clears lock
	reconciled, err := gw2.Reconcile(req.ClientOrderID, true, "BROKER-CONFIRMED-777")
	if err != nil {
		t.Fatalf("Reconcile failed: %v", err)
	}
	if reconciled.AmbiguousLocked || reconciled.State != domain.DispatchReconciledConfirmed {
		t.Fatalf("unexpected reconciled state: %+v", reconciled)
	}
}

func TestPartialUnavailableSourcesStillRouteEligibleBrokers(t *testing.T) {
	snap, err := fixture.LoadSnapshot(fixturesDir())
	if err != nil {
		t.Fatalf("LoadSnapshot failed: %v", err)
	}
	// Mark zerodha UNAVAILABLE and drop dhan quotes
	for i := range snap.Health {
		if snap.Health[i].Broker == "zerodha" {
			snap.Health[i].Status = domain.HealthUnavailable
		}
	}
	var filteredQuotes []domain.BrokerQuote
	for _, q := range snap.Quotes {
		if q.Broker != "dhan" {
			filteredQuotes = append(filteredQuotes, q)
		}
	}
	snap.Quotes = filteredQuotes

	eng := router.NewEngine()
	req := domain.RouteRequest{
		SchemaVersion: domain.SchemaVersionV1,
		RequestID:     "int-partial-001",
		CorrelationID: "corr-int-partial",
		ClientOrderID: "cid-int-partial",
		ExecutionMode: domain.ModeFixture,
		Instrument: domain.Instrument{
			Symbol:        "RELIANCE",
			Segment:       domain.SegmentEQCash,
			AllowedVenues: []domain.Venue{domain.VenueNSE},
			LotSize:       1,
			TickSizePaise: 5,
		},
		Side:              domain.SideBuy,
		Quantity:          25,
		OrderType:         domain.OrderTypeLimit,
		Product:           domain.ProductCNC,
		LimitPricePaise:   domain.Int64Ptr(128500),
		EvaluationTimeUTC: "2026-11-28T03:45:00Z",
		MaxQuoteAgeMs:     2000,
		MinHealthScoreBps: 8000,
	}
	dec := eng.Route(context.Background(), req, snap)
	if dec.Status != domain.StatusRouted {
		t.Fatalf("expected ROUTED via remaining healthy brokers, got %s(%s)", dec.Status, dec.ErrorCode)
	}
	if dec.SelectedRoute.Broker == "zerodha" || dec.SelectedRoute.Broker == "dhan" {
		t.Fatalf("unavailable/missing-quote broker should not be selected, got %s", dec.SelectedRoute.Broker)
	}
}

func TestCorpusReplayIsDeterministic(t *testing.T) {
	snap, err := fixture.LoadSnapshot(fixturesDir())
	if err != nil {
		t.Fatalf("LoadSnapshot failed: %v", err)
	}
	corpus, err := fixture.LoadCorpus(fixturesDir())
	if err != nil {
		t.Fatalf("LoadCorpus failed: %v", err)
	}
	eng := router.NewEngine()
	r1 := replay.RunCorpusReplay(context.Background(), eng, corpus.Seed, corpus.Orders, snap)
	r2 := replay.RunCorpusReplay(context.Background(), eng, corpus.Seed, corpus.Orders, snap)

	b1, _ := json.Marshal(r1)
	b2, _ := json.Marshal(r2)
	if !bytes.Equal(b1, b2) {
		t.Fatalf("corpus replay is non-deterministic across identical runs")
	}
	if len(r1.Baselines) != 5 {
		t.Fatalf("expected 5 strategies in corpus replay, got %d", len(r1.Baselines))
	}
}

func TestHTTPServiceEndpointsAndPrometheusMetrics(t *testing.T) {
	snap, err := fixture.LoadSnapshot(fixturesDir())
	if err != nil {
		t.Fatalf("LoadSnapshot failed: %v", err)
	}
	corpus, err := fixture.LoadCorpus(fixturesDir())
	if err != nil {
		t.Fatalf("LoadCorpus failed: %v", err)
	}
	st, _ := store.NewFileJournalStore("")
	var logBuf bytes.Buffer
	srv := &api.Server{
		Mode:        domain.ModeFixture,
		Engine:      router.NewEngine(),
		Gateway:     gateway.NewPaperGateway(st),
		Store:       st,
		Snapshot:    snap,
		Metrics:     observability.NewMetrics(),
		Logger:      observability.NewRedactedLogger(&logBuf),
		EvalTimeout: 250 * time.Millisecond,
	}
	handler := srv.Handler()

	// 1. /healthz
	recHealth := httptest.NewRecorder()
	reqHealth := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	handler.ServeHTTP(recHealth, reqHealth)
	if recHealth.Code != http.StatusOK {
		t.Fatalf("/healthz failed: status=%d body=%s", recHealth.Code, recHealth.Body.String())
	}

	// 2. POST /v1/execute
	body, _ := json.Marshal(corpus.Orders[0])
	recExec := httptest.NewRecorder()
	reqExec := httptest.NewRequest(http.MethodPost, "/v1/execute", bytes.NewReader(body))
	reqExec.Header.Set("Content-Type", "application/json")
	handler.ServeHTTP(recExec, reqExec)
	if recExec.Code != http.StatusOK {
		t.Fatalf("/v1/execute failed: status=%d body=%s", recExec.Code, recExec.Body.String())
	}

	// 3. GET /metrics (Prometheus format, no account_id leakage)
	recMet := httptest.NewRecorder()
	reqMet := httptest.NewRequest(http.MethodGet, "/metrics", nil)
	handler.ServeHTTP(recMet, reqMet)
	if recMet.Code != http.StatusOK {
		t.Fatalf("/metrics failed: status=%d", recMet.Code)
	}
	metText := recMet.Body.String()
	if !strings.Contains(metText, "sor_route_requests_total 1") || !strings.Contains(metText, "sor_dispatch_outcomes_total") {
		t.Fatalf("expected Prometheus metrics in /metrics output:\n%s", metText)
	}
	if strings.Contains(metText, "SYNTH-ZRD-001") || strings.Contains(logBuf.String(), "SYNTH-ZRD-001") {
		t.Fatalf("raw account_id leaked into metrics or logs")
	}
}
