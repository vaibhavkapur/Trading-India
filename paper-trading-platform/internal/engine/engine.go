package engine

import (
	"fmt"
	"sort"
	"sync"
	"time"

	"trading-india/paper-trading-platform/internal/charges"
	"trading-india/paper-trading-platform/internal/domain"
	"trading-india/paper-trading-platform/internal/ledger"
	"trading-india/paper-trading-platform/internal/observability"
	"trading-india/paper-trading-platform/internal/session"
	"trading-india/paper-trading-platform/internal/store"
)

// EventType identifies live state transitions streamed to dashboard subscribers.
type EventType string

const (
	EventAccountCreated EventType = "ACCOUNT_CREATED"
	EventQuote          EventType = "QUOTE"
	EventStalePause     EventType = "STALE_PAUSE"
	EventOrderUpdate    EventType = "ORDER_UPDATE"
	EventFill           EventType = "FILL"
)

// Event is broadcast to WebSocket / in-process subscribers without sensitive payloads.
type Event struct {
	Type         EventType `json:"type"`
	TimestampUTC time.Time `json:"timestamp_utc"`
	Payload      any       `json:"payload"`
}

// Config configures the simulated paper trading engine.
type Config struct {
	Mode              domain.TradingMode
	FillModel         domain.FillModelVersion
	ChargeSchedule    charges.Schedule
	SessionConfig     session.Config
	MaxStaleDuration  time.Duration
	Env               map[string]string // checked for live broker credentials; defaults to os.Environ()
	MarketBuyBufferBp int64             // extra reserve buffer in bps for MARKET BUY orders (default 100 = 1%)
}

// DefaultConfig returns safe offline defaults in fixture mode.
func DefaultConfig() Config {
	return Config{
		Mode:              domain.ModeFixture,
		FillModel:         domain.DefaultFillModel(),
		ChargeSchedule:    charges.DefaultSchedule(),
		SessionConfig:     session.DefaultConfig(),
		MaxStaleDuration:  5 * time.Second,
		MarketBuyBufferBp: 100,
	}
}

// Engine coordinates order validation, session checks, stale-feed guards, simulated matching, and ledger settlement.
type Engine struct {
	mu             sync.RWMutex
	cfg            Config
	guardResult    domain.CredentialGuardResult
	ledger         *ledger.Ledger
	store          store.Store
	metrics        *observability.Metrics
	logger         *observability.Logger
	instruments    map[string]domain.Instrument
	latestQuotes   map[string]domain.Quote
	staleByInstr   map[string]bool
	orders         map[string]*domain.SimOrder
	orderSeq       int64
	orderOrder     []string // submission order for deterministic FIFO matching
	clientOrderIdx map[string]string
	fills          []domain.SimFill
	fillSeq        int64
	lastClockUTC   time.Time
	subscribers    map[int]chan Event
	nextSubID      int
}

// New constructs an Engine after enforcing mode validation and live-credential isolation.
func New(cfg Config, st store.Store, logger *observability.Logger) (*Engine, error) {
	mode, err := domain.ValidateMode(string(cfg.Mode))
	if err != nil {
		return nil, err
	}
	cfg.Mode = mode
	if err := cfg.FillModel.Validate(); err != nil {
		return nil, err
	}
	if cfg.MaxStaleDuration <= 0 {
		cfg.MaxStaleDuration = 5 * time.Second
	}
	if cfg.MarketBuyBufferBp <= 0 {
		cfg.MarketBuyBufferBp = 100
	}
	env := cfg.Env
	if env == nil {
		env = domain.CurrentEnvMap()
	}
	guardRes, err := domain.CheckNoLiveCredentials(env, mode)
	if err != nil {
		return nil, err
	}
	if st == nil {
		st = store.NewMemoryStore()
	}
	if logger == nil {
		logger = observability.NewLogger(nil, 200)
	}
	return &Engine{
		cfg:            cfg,
		guardResult:    guardRes,
		ledger:         ledger.New(),
		store:          st,
		metrics:        observability.NewMetrics(),
		logger:         logger,
		instruments:    make(map[string]domain.Instrument),
		latestQuotes:   make(map[string]domain.Quote),
		staleByInstr:   make(map[string]bool),
		orders:         make(map[string]*domain.SimOrder),
		orderOrder:     make([]string, 0, 64),
		clientOrderIdx: make(map[string]string),
		fills:          make([]domain.SimFill, 0, 64),
		subscribers:    make(map[int]chan Event),
	}, nil
}

// Subscribe registers a bounded non-blocking event channel for live updates.
func (e *Engine) Subscribe(buffer int) (int, <-chan Event) {
	if buffer <= 0 {
		buffer = 64
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	e.nextSubID++
	id := e.nextSubID
	ch := make(chan Event, buffer)
	e.subscribers[id] = ch
	return id, ch
}

func (e *Engine) Unsubscribe(id int) {
	e.mu.Lock()
	defer e.mu.Unlock()
	if ch, ok := e.subscribers[id]; ok {
		close(ch)
		delete(e.subscribers, id)
	}
}

func (e *Engine) emitLocked(ev Event) {
	for _, ch := range e.subscribers {
		select {
		case ch <- ev:
		default:
			// Drop oldest-style overflow protection: bounded queue never blocks matching.
		}
	}
}

func (e *Engine) GuardResult() domain.CredentialGuardResult {
	e.mu.RLock()
	defer e.mu.RUnlock()
	return e.guardResult
}

func (e *Engine) Config() Config {
	e.mu.RLock()
	defer e.mu.RUnlock()
	return e.cfg
}

func (e *Engine) Metrics() *observability.Metrics { return e.metrics }
func (e *Engine) Logger() *observability.Logger   { return e.logger }
func (e *Engine) Ledger() *ledger.Ledger          { return e.ledger }
func (e *Engine) Store() store.Store              { return e.store }

// RegisterInstrument adds or updates a canonical instrument contract.
func (e *Engine) RegisterInstrument(inst domain.Instrument) error {
	if err := inst.Validate(); err != nil {
		return err
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	e.instruments[inst.ID] = inst
	return nil
}

func (e *Engine) ListInstruments() []domain.Instrument {
	e.mu.RLock()
	defer e.mu.RUnlock()
	out := make([]domain.Instrument, 0, len(e.instruments))
	for _, inst := range e.instruments {
		out = append(out, inst)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].ID < out[j].ID })
	return out
}

// CreateAccount funds a new virtual paper account and persists the FUNDING entry.
func (e *Engine) CreateAccount(id, name string, initialCashPaise domain.Paise, nowUTC time.Time) (domain.PaperAccount, error) {
	e.mu.Lock()
	defer e.mu.Unlock()

	acct, entry, err := e.ledger.CreateAccount(id, name, e.cfg.Mode, initialCashPaise, nowUTC)
	if err != nil {
		return domain.PaperAccount{}, err
	}
	if err := e.store.Append(store.WALCreateAccount, acct); err != nil {
		return domain.PaperAccount{}, err
	}
	if err := e.store.Append(store.WALLedgerEntry, entry); err != nil {
		return domain.PaperAccount{}, err
	}
	e.lastClockUTC = maxTime(e.lastClockUTC, nowUTC.UTC())
	e.logger.Log(nowUTC, "INFO", "account_created", "", map[string]any{
		"account_id":         acct.ID,
		"mode":               acct.Mode,
		"initial_cash_paise": acct.InitialCashPaise,
	})
	e.emitLocked(Event{Type: EventAccountCreated, TimestampUTC: nowUTC.UTC(), Payload: acct})
	return acct, nil
}

// SubmitOrder validates, reserves buying power or shares, records the SimOrder, and attempts matching if eligible.
func (e *Engine) SubmitOrder(req domain.OrderRequest) (domain.SimOrder, error) {
	e.mu.Lock()
	defer e.mu.Unlock()

	e.metrics.IncOrderSubmitted()
	nowUTC := req.SubmittedAtUTC.UTC()
	if nowUTC.IsZero() {
		nowUTC = time.Now().UTC()
	}
	e.lastClockUTC = maxTime(e.lastClockUTC, nowUTC)

	corrID := req.CorrelationID
	if corrID == "" {
		corrID = fmt.Sprintf("corr-%d", e.orderSeq+1)
	}

	// Basic structural validation
	if req.AccountID == "" || req.InstrumentID == "" || req.ClientOrderID == "" {
		e.metrics.IncOrderRejected(domain.ErrCodeInvalidInput)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeInvalidInput, "account_id, instrument_id, and client_order_id are required", nil)
	}
	if req.Side != domain.SideBuy && req.Side != domain.SideSell {
		e.metrics.IncOrderRejected(domain.ErrCodeInvalidInput)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeInvalidInput, "side must be BUY or SELL", nil)
	}
	if req.OrderType != domain.OrderTypeMarket && req.OrderType != domain.OrderTypeLimit {
		e.metrics.IncOrderRejected(domain.ErrCodeInvalidInput)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeInvalidInput, "order_type must be MARKET or LIMIT", nil)
	}
	if req.Product == "" {
		req.Product = domain.ProductCNC
	}
	if req.Product != domain.ProductCNC && req.Product != domain.ProductMIS {
		e.metrics.IncOrderRejected(domain.ErrCodeInvalidInput)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeInvalidInput, "product must be CNC or MIS", nil)
	}
	if req.Quantity <= 0 {
		e.metrics.IncOrderRejected(domain.ErrCodeInvalidInput)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeInvalidInput, "quantity must be positive", nil)
	}
	if req.OrderType == domain.OrderTypeLimit && (req.LimitPricePaise == nil || *req.LimitPricePaise <= 0) {
		e.metrics.IncOrderRejected(domain.ErrCodeInvalidInput)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeInvalidInput, "limit_price_paise must be positive for LIMIT orders", nil)
	}

	// Idempotency / duplicate client_order_id protection
	idxKey := req.AccountID + "|" + req.ClientOrderID
	if existingID, dup := e.clientOrderIdx[idxKey]; dup {
		e.metrics.IncOrderRejected(domain.ErrCodeDuplicateID)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeDuplicateID, "duplicate client_order_id for account", map[string]string{"existing_order_id": existingID})
	}

	inst, ok := e.instruments[req.InstrumentID]
	if !ok {
		e.metrics.IncOrderRejected(domain.ErrCodeInstrumentNotFound)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeInstrumentNotFound, "instrument not registered", map[string]string{"instrument_id": req.InstrumentID})
	}

	e.orderSeq++
	orderID := fmt.Sprintf("ORD-%06d", e.orderSeq)
	ord := &domain.SimOrder{
		SchemaVersion:    domain.SchemaSimOrder,
		ID:               orderID,
		ClientOrderID:    req.ClientOrderID,
		AccountID:        req.AccountID,
		Mode:             e.cfg.Mode,
		InstrumentID:     inst.ID,
		Exchange:         inst.Exchange,
		Segment:          inst.Segment,
		Side:             req.Side,
		OrderType:        req.OrderType,
		Product:          req.Product,
		Quantity:         req.Quantity,
		FilledQty:        0,
		RemainingQty:     req.Quantity,
		LimitPricePaise:  clonePaisePtr(req.LimitPricePaise),
		Status:           domain.OrderStatusNew,
		FillModelVersion: e.cfg.FillModel.Version,
		CorrelationID:    corrID,
		CreatedAtUTC:     nowUTC,
		EffectiveAtUTC:   nowUTC.Add(time.Duration(e.cfg.FillModel.LatencyMs) * time.Millisecond),
		UpdatedAtUTC:     nowUTC,
	}

	rejectOrder := func(err error) (domain.SimOrder, error) {
		de, _ := err.(*domain.DomainError)
		code := domain.ErrCodeInvalidInput
		msg := err.Error()
		if de != nil {
			code = de.Code
			msg = de.Message
		}
		ord.Status = domain.OrderStatusRejected
		ord.RemainingQty = 0
		ord.RejectCode = code
		ord.RejectReason = msg
		ord.UpdatedAtUTC = nowUTC
		e.orders[ord.ID] = ord
		e.orderOrder = append(e.orderOrder, ord.ID)
		e.clientOrderIdx[idxKey] = ord.ID
		_ = e.store.Append(store.WALOrder, *ord)
		e.metrics.IncOrderRejected(code)
		e.logger.Log(nowUTC, "WARN", "order_rejected", corrID, map[string]any{
			"order_id":      ord.ID,
			"instrument_id": ord.InstrumentID,
			"reject_code":   code,
		})
		e.emitLocked(Event{Type: EventOrderUpdate, TimestampUTC: nowUTC, Payload: cloneOrder(*ord)})
		return cloneOrder(*ord), err
	}

	// 1. Indian exchange session check
	if err := e.cfg.SessionConfig.CheckOrderSubmission(nowUTC); err != nil {
		return rejectOrder(err)
	}

	// 2. Lot size & tick size contract validation
	if req.Quantity%inst.LotSize != 0 {
		return rejectOrder(domain.NewError(domain.ErrCodeInvalidLotSize,
			fmt.Sprintf("quantity %d is not a multiple of lot size %d for %s", req.Quantity, inst.LotSize, inst.ID),
			map[string]string{"lot_size": fmt.Sprintf("%d", inst.LotSize)}))
	}
	if req.OrderType == domain.OrderTypeLimit && (*req.LimitPricePaise)%inst.TickSizePaise != 0 {
		return rejectOrder(domain.NewError(domain.ErrCodeInvalidTickSize,
			fmt.Sprintf("limit price %d paise is not aligned to tick size %d paise", *req.LimitPricePaise, inst.TickSizePaise),
			map[string]string{"tick_size_paise": fmt.Sprintf("%d", inst.TickSizePaise)}))
	}

	// 3. Reserve buying power (BUY) or held inventory (CNC SELL)
	if req.Side == domain.SideBuy {
		var refPrice domain.Paise
		if req.OrderType == domain.OrderTypeLimit {
			refPrice = *req.LimitPricePaise
		} else {
			q, hasQuote := e.latestQuotes[inst.ID]
			if !hasQuote {
				return rejectOrder(domain.NewError(domain.ErrCodeUnavailableSource, "no reference quote available to size MARKET BUY reserve", map[string]string{"instrument_id": inst.ID}))
			}
			if e.isQuoteStaleLocked(q, nowUTC) {
				e.staleByInstr[inst.ID] = true
				e.metrics.IncStalePause()
				return rejectOrder(domain.NewError(domain.ErrCodeStaleMarketData, "latest quote is stale; MARKET BUY order rejected", map[string]string{"instrument_id": inst.ID}))
			}
			if q.AskPaise != nil {
				refPrice = *q.AskPaise
			} else if q.LastPaise != nil {
				refPrice = *q.LastPaise
			} else {
				return rejectOrder(domain.NewError(domain.ErrCodeUnavailableSource, "quote lacks ask/last price for MARKET BUY", map[string]string{"instrument_id": inst.ID}))
			}
			// Add slippage + market buffer for reserve headroom
			bufferBps := e.cfg.FillModel.SlippageBps + e.cfg.MarketBuyBufferBp
			refPrice += domain.MulDivRoundHalfUp(refPrice, bufferBps, 10_000)
		}
		maxGross := req.Quantity * refPrice
		estCharges := e.cfg.ChargeSchedule.EstimateBuyReserveCharges(inst.Exchange, inst.Segment, req.Product, maxGross)
		reserveAmt := maxGross + estCharges

		ledEntry, err := e.ledger.ReserveCash(req.AccountID, ord.ID, inst.ID, reserveAmt, nowUTC)
		if err != nil {
			return rejectOrder(err)
		}
		ord.ReservedCashPaise = reserveAmt
		if err := e.store.Append(store.WALLedgerEntry, ledEntry); err != nil {
			return domain.SimOrder{}, err
		}
	} else if req.Product == domain.ProductCNC {
		if err := e.ledger.ReserveSellPosition(req.AccountID, inst.ID, req.Quantity); err != nil {
			return rejectOrder(err)
		}
	}

	ord.Status = domain.OrderStatusAccepted
	e.orders[ord.ID] = ord
	e.orderOrder = append(e.orderOrder, ord.ID)
	e.clientOrderIdx[idxKey] = ord.ID
	if err := e.store.Append(store.WALOrder, *ord); err != nil {
		return domain.SimOrder{}, err
	}
	e.metrics.IncOrderAccepted()
	e.logger.Log(nowUTC, "INFO", "order_accepted", corrID, map[string]any{
		"order_id":            ord.ID,
		"instrument_id":       ord.InstrumentID,
		"side":                ord.Side,
		"order_type":          ord.OrderType,
		"quantity":            ord.Quantity,
		"reserved_cash_paise": ord.ReservedCashPaise,
	})
	e.emitLocked(Event{Type: EventOrderUpdate, TimestampUTC: nowUTC, Payload: cloneOrder(*ord)})

	// If latency is 0 and we already have a fresh quote in continuous session, match immediately.
	if e.cfg.FillModel.LatencyMs == 0 {
		if q, ok := e.latestQuotes[inst.ID]; ok && !e.isQuoteStaleLocked(q, nowUTC) {
			e.matchInstrumentLocked(inst.ID, q, nowUTC)
		}
	}

	return cloneOrder(*ord), nil
}

// CancelOrder cancels an open or partially filled order and releases remaining reserved cash/shares.
func (e *Engine) CancelOrder(orderID string, nowUTC time.Time) (domain.SimOrder, error) {
	e.mu.Lock()
	defer e.mu.Unlock()

	nowUTC = nowUTC.UTC()
	e.lastClockUTC = maxTime(e.lastClockUTC, nowUTC)

	ord, ok := e.orders[orderID]
	if !ok {
		e.metrics.RecordError(domain.ErrCodeOrderNotFound)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeOrderNotFound, "order not found", map[string]string{"order_id": orderID})
	}
	if err := e.cfg.SessionConfig.CheckOrderCancellation(nowUTC); err != nil {
		e.metrics.RecordError(domain.ErrCodeMarketClosed)
		return domain.SimOrder{}, err
	}
	if ord.Status != domain.OrderStatusAccepted && ord.Status != domain.OrderStatusPartiallyFilled {
		e.metrics.RecordError(domain.ErrCodeInvalidOrderState)
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeInvalidOrderState,
			fmt.Sprintf("cannot cancel order in status %s", ord.Status),
			map[string]string{"order_id": orderID, "status": string(ord.Status)})
	}

	if ord.Side == domain.SideBuy && ord.ReservedCashPaise > 0 {
		entry, err := e.ledger.ReleaseCash(ord.AccountID, ord.ID, ord.InstrumentID, ord.ReservedCashPaise, "Release cash on order cancel", nowUTC)
		if err != nil {
			return domain.SimOrder{}, err
		}
		if err := e.store.Append(store.WALLedgerEntry, entry); err != nil {
			return domain.SimOrder{}, err
		}
		ord.ReservedCashPaise = 0
	} else if ord.Side == domain.SideSell && ord.Product == domain.ProductCNC && ord.RemainingQty > 0 {
		e.ledger.ReleaseSellPosition(ord.AccountID, ord.InstrumentID, ord.RemainingQty)
	}

	ord.Status = domain.OrderStatusCancelled
	ord.RemainingQty = 0
	ord.CancelledAtUTC = domain.PtrTime(nowUTC)
	ord.UpdatedAtUTC = nowUTC
	if err := e.store.Append(store.WALOrder, *ord); err != nil {
		return domain.SimOrder{}, err
	}
	e.metrics.IncOrderCancelled()
	e.logger.Log(nowUTC, "INFO", "order_cancelled", ord.CorrelationID, map[string]any{
		"order_id":   ord.ID,
		"filled_qty": ord.FilledQty,
	})
	e.emitLocked(Event{Type: EventOrderUpdate, TimestampUTC: nowUTC, Payload: cloneOrder(*ord)})
	return cloneOrder(*ord), nil
}

// OnQuote processes an incoming market quote at engine clock time nowUTC.
// If the quote violates the stale-data guard, matching for that instrument is paused without filling orders.
func (e *Engine) OnQuote(q domain.Quote, nowUTC time.Time) ([]domain.SimFill, error) {
	if err := q.Validate(); err != nil {
		e.metrics.RecordError(domain.ErrCodeInvalidInput)
		return nil, err
	}
	nowUTC = nowUTC.UTC()

	e.mu.Lock()
	defer e.mu.Unlock()

	e.metrics.IncQuoteProcessed()
	e.lastClockUTC = maxTime(e.lastClockUTC, nowUTC)

	age := nowUTC.Sub(q.ObservedAtUTC.UTC())
	ingestLag := q.IngestedAtUTC.UTC().Sub(q.ObservedAtUTC.UTC())
	isStale := age > e.cfg.MaxStaleDuration || ingestLag > e.cfg.MaxStaleDuration
	reason := ""
	if age > e.cfg.MaxStaleDuration {
		reason = fmt.Sprintf("quote age %dms exceeds max_stale %dms", age.Milliseconds(), e.cfg.MaxStaleDuration.Milliseconds())
	} else if ingestLag > e.cfg.MaxStaleDuration {
		reason = fmt.Sprintf("ingest lag %dms exceeds max_stale %dms", ingestLag.Milliseconds(), e.cfg.MaxStaleDuration.Milliseconds())
	}

	e.metrics.UpdateFreshness(observability.FeedFreshness{
		InstrumentID:  q.InstrumentID,
		Source:        q.Source,
		ObservedAtUTC: q.ObservedAtUTC.UTC(),
		IngestedAtUTC: q.IngestedAtUTC.UTC(),
		AgeMs:         age.Milliseconds(),
		Stale:         isStale,
		Reason:        reason,
	})

	if isStale {
		e.staleByInstr[q.InstrumentID] = true
		e.metrics.IncStalePause()
		e.logger.Log(nowUTC, "WARN", "matching_paused_stale_feed", "", map[string]any{
			"instrument_id": q.InstrumentID,
			"quote_id":      q.ID,
			"age_ms":        age.Milliseconds(),
			"reason":        reason,
		})
		e.emitLocked(Event{
			Type:         EventStalePause,
			TimestampUTC: nowUTC,
			Payload: map[string]any{
				"instrument_id": q.InstrumentID,
				"quote_id":      q.ID,
				"reason":        reason,
			},
		})
		return nil, nil
	}

	e.staleByInstr[q.InstrumentID] = false
	e.latestQuotes[q.InstrumentID] = q
	e.emitLocked(Event{Type: EventQuote, TimestampUTC: nowUTC, Payload: q})

	fills := e.matchInstrumentLocked(q.InstrumentID, q, nowUTC)
	return fills, nil
}

// CheckStaleness evaluates all active instrument quotes against nowUTC and pauses matching for stale feeds.
func (e *Engine) CheckStaleness(nowUTC time.Time) []string {
	nowUTC = nowUTC.UTC()
	e.mu.Lock()
	defer e.mu.Unlock()
	e.lastClockUTC = maxTime(e.lastClockUTC, nowUTC)

	var paused []string
	for instrID, q := range e.latestQuotes {
		age := nowUTC.Sub(q.ObservedAtUTC.UTC())
		if age > e.cfg.MaxStaleDuration {
			if !e.staleByInstr[instrID] {
				e.staleByInstr[instrID] = true
				e.metrics.IncStalePause()
				e.logger.Log(nowUTC, "WARN", "matching_paused_stale_clock", "", map[string]any{
					"instrument_id": instrID,
					"age_ms":        age.Milliseconds(),
				})
				e.emitLocked(Event{
					Type:         EventStalePause,
					TimestampUTC: nowUTC,
					Payload: map[string]any{
						"instrument_id": instrID,
						"age_ms":        age.Milliseconds(),
						"reason":        "quote expired past stale threshold",
					},
				})
			}
			e.metrics.UpdateFreshness(observability.FeedFreshness{
				InstrumentID:  instrID,
				Source:        q.Source,
				ObservedAtUTC: q.ObservedAtUTC.UTC(),
				IngestedAtUTC: q.IngestedAtUTC.UTC(),
				AgeMs:         age.Milliseconds(),
				Stale:         true,
				Reason:        "quote expired past stale threshold",
			})
			paused = append(paused, instrID)
		}
	}
	sort.Strings(paused)
	return paused
}

func (e *Engine) isQuoteStaleLocked(q domain.Quote, nowUTC time.Time) bool {
	return nowUTC.Sub(q.ObservedAtUTC.UTC()) > e.cfg.MaxStaleDuration ||
		q.IngestedAtUTC.UTC().Sub(q.ObservedAtUTC.UTC()) > e.cfg.MaxStaleDuration
}

// matchInstrumentLocked attempts to fill eligible resting orders for instrID against a fresh quote.
func (e *Engine) matchInstrumentLocked(instrID string, q domain.Quote, nowUTC time.Time) []domain.SimFill {
	start := time.Now()
	defer func() {
		e.metrics.ObserveMatchDuration(time.Since(start))
	}()

	sess := e.cfg.SessionConfig.Evaluate(nowUTC)
	if !sess.CanMatch {
		return nil
	}
	if e.staleByInstr[instrID] || e.isQuoteStaleLocked(q, nowUTC) {
		return nil
	}
	inst, ok := e.instruments[instrID]
	if !ok {
		return nil
	}

	// Track remaining top-of-book liquidity budget for this quote tick so multiple orders share real depth.
	availAskQty := int64(0)
	if q.AskSize != nil && *q.AskSize > 0 {
		availAskQty = computeLiquiditySlice(*q.AskSize, e.cfg.FillModel.MaxParticipationPct, inst.LotSize)
	}
	availBidQty := int64(0)
	if q.BidSize != nil && *q.BidSize > 0 {
		availBidQty = computeLiquiditySlice(*q.BidSize, e.cfg.FillModel.MaxParticipationPct, inst.LotSize)
	}

	var generated []domain.SimFill

	for _, orderID := range e.orderOrder {
		ord := e.orders[orderID]
		if ord.InstrumentID != instrID {
			continue
		}
		if ord.Status != domain.OrderStatusAccepted && ord.Status != domain.OrderStatusPartiallyFilled {
			continue
		}
		if ord.RemainingQty <= 0 {
			continue
		}
		// Enforce explicit latency assumption
		if nowUTC.Before(ord.EffectiveAtUTC) {
			continue
		}

		var execPrice domain.Paise
		var availQty int64

		if ord.Side == domain.SideBuy {
			if q.AskPaise == nil || availAskQty < inst.LotSize {
				continue
			}
			execPrice = applySlippage(*q.AskPaise, e.cfg.FillModel.SlippageBps, inst.TickSizePaise, domain.SideBuy)
			if ord.OrderType == domain.OrderTypeLimit {
				if execPrice > *ord.LimitPricePaise {
					continue
				}
				if !e.cfg.FillModel.PriceImprovement {
					execPrice = *ord.LimitPricePaise
				}
			}
			availQty = availAskQty
		} else {
			if q.BidPaise == nil || availBidQty < inst.LotSize {
				continue
			}
			execPrice = applySlippage(*q.BidPaise, e.cfg.FillModel.SlippageBps, inst.TickSizePaise, domain.SideSell)
			if ord.OrderType == domain.OrderTypeLimit {
				if execPrice < *ord.LimitPricePaise {
					continue
				}
				if !e.cfg.FillModel.PriceImprovement {
					execPrice = *ord.LimitPricePaise
				}
			}
			availQty = availBidQty
		}

		fillQty := ord.RemainingQty
		if fillQty > availQty {
			if !e.cfg.FillModel.PartialFillEnabled {
				continue
			}
			fillQty = (availQty / inst.LotSize) * inst.LotSize
			if fillQty <= 0 {
				continue
			}
		}

		gross := fillQty * execPrice
		chargeBreakdown := e.cfg.ChargeSchedule.Calculate(inst.Exchange, inst.Segment, ord.Product, ord.Side, gross)
		isPartial := fillQty < ord.RemainingQty

		var reserveConsumed domain.Paise
		if ord.Side == domain.SideBuy {
			if !isPartial {
				reserveConsumed = ord.ReservedCashPaise
			} else {
				reserveConsumed = domain.MulDivRoundHalfUp(ord.ReservedCashPaise, fillQty, ord.RemainingQty)
				if reserveConsumed > ord.ReservedCashPaise {
					reserveConsumed = ord.ReservedCashPaise
				}
			}
		}

		netCashDelta := -(gross + chargeBreakdown.TotalPaise)
		if ord.Side == domain.SideSell {
			netCashDelta = gross - chargeBreakdown.TotalPaise
		}

		e.fillSeq++
		fill := domain.SimFill{
			SchemaVersion:      domain.SchemaSimFill,
			ID:                 fmt.Sprintf("FILL-%06d", e.fillSeq),
			Sequence:           e.fillSeq,
			OrderID:            ord.ID,
			AccountID:          ord.AccountID,
			InstrumentID:       ord.InstrumentID,
			Side:               ord.Side,
			Product:            ord.Product,
			Quantity:           fillQty,
			PricePaise:         execPrice,
			GrossValuePaise:    gross,
			Charges:            chargeBreakdown,
			NetCashDeltaPaise:  netCashDelta,
			FillModelVersion:   e.cfg.FillModel.Version,
			QuoteID:            q.ID,
			QuoteSource:        q.Source,
			QuoteObservedAtUTC: q.ObservedAtUTC.UTC(),
			QuoteIngestedAtUTC: q.IngestedAtUTC.UTC(),
			ExecutedAtUTC:      nowUTC,
			Partial:            isPartial,
		}

		entries, err := e.ledger.ApplyFill(fill, reserveConsumed)
		if err != nil {
			e.logger.Log(nowUTC, "ERROR", "fill_settlement_failed", ord.CorrelationID, map[string]any{
				"order_id": ord.ID,
				"error":    err.Error(),
			})
			continue
		}

		// Consume tick liquidity
		if ord.Side == domain.SideBuy {
			availAskQty -= fillQty
			ord.ReservedCashPaise -= reserveConsumed
		} else {
			availBidQty -= fillQty
		}

		ord.FilledQty += fillQty
		ord.RemainingQty -= fillQty
		ord.UpdatedAtUTC = nowUTC
		if ord.RemainingQty == 0 {
			ord.Status = domain.OrderStatusFilled
		} else {
			ord.Status = domain.OrderStatusPartiallyFilled
		}

		e.fills = append(e.fills, fill)
		_ = e.store.Append(store.WALFill, fill)
		_ = e.store.Append(store.WALOrder, *ord)
		for _, le := range entries {
			_ = e.store.Append(store.WALLedgerEntry, le)
		}

		e.metrics.IncFill(isPartial)
		e.logger.Log(nowUTC, "INFO", "order_filled", ord.CorrelationID, map[string]any{
			"fill_id":       fill.ID,
			"order_id":      ord.ID,
			"quantity":      fill.Quantity,
			"price_paise":   fill.PricePaise,
			"charges_paise": fill.Charges.TotalPaise,
			"partial":       isPartial,
		})
		e.emitLocked(Event{Type: EventFill, TimestampUTC: nowUTC, Payload: fill})
		e.emitLocked(Event{Type: EventOrderUpdate, TimestampUTC: nowUTC, Payload: cloneOrder(*ord)})
		generated = append(generated, fill)
	}

	return generated
}

func computeLiquiditySlice(bookSize, maxParticipationPct, lotSize int64) int64 {
	if bookSize < lotSize || lotSize <= 0 {
		return 0
	}
	allowed := (bookSize * maxParticipationPct) / 100
	lots := allowed / lotSize
	if lots == 0 && maxParticipationPct > 0 {
		lots = 1
	}
	return lots * lotSize
}

func applySlippage(price domain.Paise, slippageBps int64, tick domain.Paise, side domain.Side) domain.Paise {
	if slippageBps <= 0 {
		return price
	}
	delta := domain.MulDivRoundHalfUp(price, slippageBps, 10_000)
	if tick > 1 && delta > 0 {
		// Round adverse slippage up to the next tick increment.
		rem := delta % tick
		if rem != 0 {
			delta += tick - rem
		}
	}
	if side == domain.SideBuy {
		return price + delta
	}
	res := price - delta
	if res <= 0 {
		return tick
	}
	return res
}

// FreshQuotes returns only currently non-stale quotes for accurate mark-to-market valuation.
func (e *Engine) FreshQuotes() map[string]domain.Quote {
	e.mu.RLock()
	defer e.mu.RUnlock()
	out := make(map[string]domain.Quote)
	for instrID, q := range e.latestQuotes {
		if !e.staleByInstr[instrID] {
			out[instrID] = q
		}
	}
	return out
}

func (e *Engine) SnapshotAccount(accountID string) (domain.PaperAccount, []domain.Position, error) {
	return e.ledger.SnapshotAccount(accountID, e.FreshQuotes())
}

func (e *Engine) ListAccounts() []domain.PaperAccount {
	ids := e.ledger.ListAccountIDs()
	marks := e.FreshQuotes()
	out := make([]domain.PaperAccount, 0, len(ids))
	for _, id := range ids {
		if acct, _, err := e.ledger.SnapshotAccount(id, marks); err == nil {
			out = append(out, acct)
		}
	}
	return out
}

func (e *Engine) ListOrders(accountID string) []domain.SimOrder {
	e.mu.RLock()
	defer e.mu.RUnlock()
	out := make([]domain.SimOrder, 0, len(e.orderOrder))
	for _, id := range e.orderOrder {
		o := e.orders[id]
		if accountID == "" || o.AccountID == accountID {
			out = append(out, cloneOrder(*o))
		}
	}
	return out
}

func (e *Engine) GetOrder(orderID string) (domain.SimOrder, error) {
	e.mu.RLock()
	defer e.mu.RUnlock()
	o, ok := e.orders[orderID]
	if !ok {
		return domain.SimOrder{}, domain.NewError(domain.ErrCodeOrderNotFound, "order not found", map[string]string{"order_id": orderID})
	}
	return cloneOrder(*o), nil
}

func (e *Engine) ListFills(accountID string) []domain.SimFill {
	e.mu.RLock()
	defer e.mu.RUnlock()
	out := make([]domain.SimFill, 0, len(e.fills))
	for _, f := range e.fills {
		if accountID == "" || f.AccountID == accountID {
			out = append(out, f)
		}
	}
	return out
}

func (e *Engine) IsStale(instrumentID string) bool {
	e.mu.RLock()
	defer e.mu.RUnlock()
	return e.staleByInstr[instrumentID]
}

func (e *Engine) LastClockUTC() time.Time {
	e.mu.RLock()
	defer e.mu.RUnlock()
	return e.lastClockUTC
}

func clonePaisePtr(p *domain.Paise) *domain.Paise {
	if p == nil {
		return nil
	}
	v := *p
	return &v
}

func cloneOrder(o domain.SimOrder) domain.SimOrder {
	o.LimitPricePaise = clonePaisePtr(o.LimitPricePaise)
	if o.CancelledAtUTC != nil {
		t := *o.CancelledAtUTC
		o.CancelledAtUTC = &t
	}
	return o
}

func maxTime(a, b time.Time) time.Time {
	if b.After(a) {
		return b
	}
	return a
}
