package server

import (
	"encoding/json"
	"io/fs"
	"net/http"
	"strings"
	"sync"
	"time"

	"trading-india/paper-trading-platform/fixtures"
	"trading-india/paper-trading-platform/internal/domain"
	"trading-india/paper-trading-platform/internal/engine"
	"trading-india/paper-trading-platform/internal/replay"
	"trading-india/paper-trading-platform/internal/store"
	"trading-india/paper-trading-platform/web"
)

// Server exposes the REST API, RFC 6455 WebSocket stream, and embedded offline P&L dashboard.
type Server struct {
	mu  sync.RWMutex
	eng *engine.Engine
	sc  replay.Scenario
	mux *http.ServeMux
}

// New creates a Server initialized with the provided Engine and scenario template.
func New(eng *engine.Engine, sc replay.Scenario) *Server {
	s := &Server{
		eng: eng,
		sc:  sc,
		mux: http.NewServeMux(),
	}
	s.routes()
	return s
}

func (s *Server) Handler() http.Handler { return s.mux }

func (s *Server) currentEngine() *engine.Engine {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return s.eng
}

func (s *Server) routes() {
	s.mux.HandleFunc("/api/health", s.handleHealth)
	s.mux.HandleFunc("/api/metrics", s.handleMetrics)
	s.mux.HandleFunc("/api/state", s.handleState)
	s.mux.HandleFunc("/api/orders", s.handleOrders)
	s.mux.HandleFunc("/api/orders/", s.handleOrderAction)
	s.mux.HandleFunc("/api/quotes", s.handleQuotes)
	s.mux.HandleFunc("/api/replay", s.handleReplay)
	s.mux.HandleFunc("/ws", s.handleWS)

	staticFS, err := fs.Sub(web.Assets, ".")
	if err == nil {
		s.mux.Handle("/", http.FileServer(http.FS(staticFS)))
	}
}

func (s *Server) handleHealth(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeErr(w, http.StatusMethodNotAllowed, domain.NewError(domain.ErrCodeInvalidInput, "GET required", nil))
		return
	}
	eng := s.currentEngine()
	clock := eng.LastClockUTC()
	if clock.IsZero() {
		clock = time.Now().UTC()
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"status":               "ok",
		"mode":                 eng.Config().Mode,
		"live_execution":       false,
		"store_kind":           eng.Store().Kind(),
		"credential_guard":     eng.GuardResult(),
		"session":              eng.Config().SessionConfig.Evaluate(clock),
		"combined_ledger_hash": eng.Ledger().CombinedLedgerHash(),
		"fill_model_version":   eng.Config().FillModel.Version,
		"fee_schedule_version": eng.Config().ChargeSchedule.Version,
	})
}

func (s *Server) handleMetrics(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeErr(w, http.StatusMethodNotAllowed, domain.NewError(domain.ErrCodeInvalidInput, "GET required", nil))
		return
	}
	eng := s.currentEngine()
	writeJSON(w, http.StatusOK, map[string]any{
		"metrics": eng.Metrics().Snapshot(),
		"logs":    eng.Logger().Recent(),
	})
}

func (s *Server) buildStatePayload(eng *engine.Engine) map[string]any {
	accts := eng.ListAccounts()
	positionsByAcct := make(map[string][]domain.Position, len(accts))
	entriesByAcct := make(map[string][]domain.LedgerEntry, len(accts))
	for _, a := range accts {
		if _, pos, err := eng.SnapshotAccount(a.ID); err == nil {
			positionsByAcct[a.ID] = pos
		}
		if ent, err := eng.Ledger().Entries(a.ID); err == nil {
			entriesByAcct[a.ID] = ent
		}
	}
	clock := eng.LastClockUTC()
	if clock.IsZero() {
		clock = time.Now().UTC()
	}
	return map[string]any{
		"mode":                 eng.Config().Mode,
		"credential_guard":     eng.GuardResult(),
		"fill_model":           eng.Config().FillModel,
		"session":              eng.Config().SessionConfig.Evaluate(clock),
		"combined_ledger_hash": eng.Ledger().CombinedLedgerHash(),
		"instruments":          eng.ListInstruments(),
		"accounts":             accts,
		"positions":            positionsByAcct,
		"ledger_entries":       entriesByAcct,
		"orders":               eng.ListOrders(""),
		"fills":                eng.ListFills(""),
		"quotes":               eng.FreshQuotes(),
		"metrics":              eng.Metrics().Snapshot(),
	}
}

func (s *Server) handleState(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet {
		writeErr(w, http.StatusMethodNotAllowed, domain.NewError(domain.ErrCodeInvalidInput, "GET required", nil))
		return
	}
	writeJSON(w, http.StatusOK, s.buildStatePayload(s.currentEngine()))
}

func (s *Server) handleOrders(w http.ResponseWriter, r *http.Request) {
	eng := s.currentEngine()
	switch r.Method {
	case http.MethodGet:
		acct := r.URL.Query().Get("account_id")
		writeJSON(w, http.StatusOK, map[string]any{"orders": eng.ListOrders(acct)})
	case http.MethodPost:
		var req domain.OrderRequest
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64*1024)).Decode(&req); err != nil {
			writeErr(w, http.StatusBadRequest, domain.NewError(domain.ErrCodeInvalidInput, "invalid JSON order payload", nil))
			return
		}
		if req.SubmittedAtUTC.IsZero() {
			clock := eng.LastClockUTC()
			if clock.IsZero() {
				clock = time.Now().UTC()
			} else {
				clock = clock.Add(100 * time.Millisecond)
			}
			req.SubmittedAtUTC = clock
		}
		ord, err := eng.SubmitOrder(req)
		if err != nil {
			status := http.StatusBadRequest
			if domain.IsCode(err, domain.ErrCodeInsufficientBuyingPower) || domain.IsCode(err, domain.ErrCodeInsufficientPosition) || domain.IsCode(err, domain.ErrCodeMarketClosed) {
				status = http.StatusUnprocessableEntity
			}
			writeJSON(w, status, map[string]any{"order": ord, "error": err})
			return
		}
		writeJSON(w, http.StatusCreated, map[string]any{"order": ord})
	default:
		writeErr(w, http.StatusMethodNotAllowed, domain.NewError(domain.ErrCodeInvalidInput, "method not allowed", nil))
	}
}

func (s *Server) handleOrderAction(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeErr(w, http.StatusMethodNotAllowed, domain.NewError(domain.ErrCodeInvalidInput, "POST required", nil))
		return
	}
	trimmed := strings.TrimPrefix(r.URL.Path, "/api/orders/")
	parts := strings.Split(trimmed, "/")
	if len(parts) != 2 || parts[1] != "cancel" {
		writeErr(w, http.StatusNotFound, domain.NewError(domain.ErrCodeInvalidInput, "unknown order action", nil))
		return
	}
	eng := s.currentEngine()
	clock := eng.LastClockUTC()
	if clock.IsZero() {
		clock = time.Now().UTC()
	} else {
		clock = clock.Add(100 * time.Millisecond)
	}
	ord, err := eng.CancelOrder(parts[0], clock)
	if err != nil {
		writeErr(w, http.StatusUnprocessableEntity, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{"order": ord})
}

func (s *Server) handleQuotes(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeErr(w, http.StatusMethodNotAllowed, domain.NewError(domain.ErrCodeInvalidInput, "POST required", nil))
		return
	}
	eng := s.currentEngine()
	var body struct {
		Quote    domain.Quote `json:"quote"`
		ClockUTC time.Time    `json:"clock_utc"`
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 64*1024)).Decode(&body); err != nil {
		writeErr(w, http.StatusBadRequest, domain.NewError(domain.ErrCodeInvalidInput, "invalid quote JSON", nil))
		return
	}
	clock := body.ClockUTC.UTC()
	if clock.IsZero() {
		clock = eng.LastClockUTC().Add(200 * time.Millisecond)
	}
	if body.Quote.ObservedAtUTC.IsZero() {
		body.Quote.ObservedAtUTC = clock
	}
	if body.Quote.IngestedAtUTC.IsZero() {
		body.Quote.IngestedAtUTC = clock
	}
	if body.Quote.SchemaVersion == "" {
		body.Quote.SchemaVersion = domain.SchemaQuote
	}
	if body.Quote.Mode == "" {
		body.Quote.Mode = eng.Config().Mode
	}
	fills, err := eng.OnQuote(body.Quote, clock)
	if err != nil {
		writeErr(w, http.StatusBadRequest, err)
		return
	}
	writeJSON(w, http.StatusOK, map[string]any{
		"fills": fills,
		"stale": eng.IsStale(body.Quote.InstrumentID),
	})
}

func (s *Server) handleReplay(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodPost {
		writeErr(w, http.StatusMethodNotAllowed, domain.NewError(domain.ErrCodeInvalidInput, "POST required", nil))
		return
	}
	sc := s.sc
	if sc.Name == "" {
		parsed, err := replay.ParseScenario(fixtures.DefaultScenarioJSON)
		if err != nil {
			writeErr(w, http.StatusInternalServerError, err)
			return
		}
		sc = parsed
	}
	res, newEng, err := replay.Run(sc, store.NewMemoryStore(), map[string]string{"TRADING_MODE": "fixture"})
	if err != nil {
		writeErr(w, http.StatusInternalServerError, err)
		return
	}
	s.mu.Lock()
	s.eng = newEng
	s.mu.Unlock()
	writeJSON(w, http.StatusOK, res)
}

func (s *Server) handleWS(w http.ResponseWriter, r *http.Request) {
	ws, err := upgradeWebSocket(w, r)
	if err != nil {
		http.Error(w, err.Error(), http.StatusBadRequest)
		return
	}
	defer ws.Close()

	eng := s.currentEngine()
	// Send initial full state snapshot
	initMsg, _ := json.Marshal(map[string]any{
		"type":    "STATE_SNAPSHOT",
		"payload": s.buildStatePayload(eng),
	})
	if err := ws.WriteText(initMsg); err != nil {
		return
	}

	subID, ch := eng.Subscribe(64)
	defer eng.Unsubscribe(subID)

	done := make(chan struct{})
	go func() {
		ws.ReadLoop()
		close(done)
	}()

	for {
		select {
		case <-done:
			return
		case ev, ok := <-ch:
			if !ok {
				return
			}
			msg, err := json.Marshal(ev)
			if err != nil {
				continue
			}
			if err := ws.WriteText(msg); err != nil {
				return
			}
		}
	}
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeErr(w http.ResponseWriter, status int, err error) {
	if de, ok := err.(*domain.DomainError); ok {
		writeJSON(w, status, map[string]any{"error": de})
		return
	}
	writeJSON(w, status, map[string]any{
		"error": domain.NewError(domain.ErrCodeInvalidInput, err.Error(), nil),
	})
}
