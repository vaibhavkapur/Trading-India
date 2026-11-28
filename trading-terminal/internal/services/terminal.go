package services

import (
	"context"
	"fmt"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"trading-india/trading-terminal/internal/adapters"
	"trading-india/trading-terminal/internal/config"
	"trading-india/trading-terminal/internal/domain"
	"trading-india/trading-terminal/internal/observability"
	"trading-india/trading-terminal/internal/store"
)

// TerminalService orchestrates account-scoped market watch, portfolio views, risk previews,
// immutable approval receipts, paper/sandbox blotter execution, and audit trails.
type TerminalService struct {
	cfg        config.Config
	market     adapters.MarketDataProvider
	portfolios adapters.PortfolioProvider
	executor   adapters.OrderExecutor
	store      store.TerminalStore
	metrics    *observability.Registry

	clockMu  sync.RWMutex
	fixedNow *time.Time

	idSeq    atomic.Int64
	snapSeq  atomic.Int64
	onEvent  func(domain.WSMessage)
	eventMu  sync.RWMutex
	readWait time.Duration
}

func NewTerminalService(
	cfg config.Config,
	market adapters.MarketDataProvider,
	portfolios adapters.PortfolioProvider,
	executor adapters.OrderExecutor,
	st store.TerminalStore,
	metrics *observability.Registry,
) *TerminalService {
	var fixed *time.Time
	if cfg.FixedNow != nil {
		t := *cfg.FixedNow
		fixed = &t
	}
	return &TerminalService{
		cfg:        cfg,
		market:     market,
		portfolios: portfolios,
		executor:   executor,
		store:      st,
		metrics:    metrics,
		fixedNow:   fixed,
		readWait:   10 * time.Millisecond,
	}
}

// SetEventSink registers a broadcast callback invoked on quote/blotter/session events.
func (s *TerminalService) SetEventSink(fn func(domain.WSMessage)) {
	s.eventMu.Lock()
	defer s.eventMu.Unlock()
	s.onEvent = fn
}

func (s *TerminalService) emit(msg domain.WSMessage) {
	s.eventMu.RLock()
	fn := s.onEvent
	s.eventMu.RUnlock()
	if fn != nil {
		fn(msg)
	}
}

// Now returns the active deterministic clock (if configured) or live UTC time.
func (s *TerminalService) Now() time.Time {
	s.clockMu.RLock()
	defer s.clockMu.RUnlock()
	if s.fixedNow != nil {
		return s.fixedNow.UTC()
	}
	return time.Now().UTC()
}

// SetFixedNow overrides the clock for deterministic demos and time-advance tests.
func (s *TerminalService) SetFixedNow(t *time.Time) {
	s.clockMu.Lock()
	defer s.clockMu.Unlock()
	if t == nil {
		s.fixedNow = nil
		return
	}
	cp := t.UTC()
	s.fixedNow = &cp
}

func (s *TerminalService) nextID(prefix string) string {
	n := s.idSeq.Add(1)
	return fmt.Sprintf("%s-%06d", prefix, n)
}

func (s *TerminalService) Config() config.Config {
	return s.cfg
}

func (s *TerminalService) Metrics() *observability.Registry {
	return s.metrics
}

// ListAccounts returns all linked accounts and their dated broker capabilities.
func (s *TerminalService) ListAccounts(ctx context.Context) ([]domain.Account, error) {
	return adapters.RetrySafeRead(ctx, 2, s.readWait, s.portfolios.ListAccounts)
}

// GetSessionState evaluates the NSE/BSE equity trading session in Asia/Kolkata.
func (s *TerminalService) GetSessionState(ctx context.Context) (domain.ExchangeSession, error) {
	holidays, err := adapters.RetrySafeRead(ctx, 2, s.readWait, s.market.Holidays)
	if err != nil {
		return domain.ExchangeSession{}, err
	}
	return domain.EvaluateSession(s.Now(), holidays), nil
}

// GetWatchlist returns the normalized watchlist strictly scoped to accountID.
func (s *TerminalService) GetWatchlist(ctx context.Context, accountID string) (domain.Watchlist, error) {
	if _, err := s.portfolios.GetAccount(ctx, accountID); err != nil {
		return domain.Watchlist{}, err
	}
	wl, err := adapters.RetrySafeRead(ctx, 2, s.readWait, func(c context.Context) (domain.Watchlist, error) {
		return s.market.GetWatchlist(c, accountID)
	})
	if err != nil {
		return domain.Watchlist{}, err
	}
	if wl.AccountID != accountID {
		s.metrics.RecordCorrectnessBlock("account_leak")
		return domain.Watchlist{}, domain.NewError(domain.ErrForbiddenAccount, "watchlist account mismatch detected")
	}
	return wl, nil
}

// GetQuotesForAccount returns freshly evaluated QuoteViews for the account's watchlist instruments.
func (s *TerminalService) GetQuotesForAccount(ctx context.Context, accountID string) ([]domain.QuoteView, domain.ExchangeSession, error) {
	wl, err := s.GetWatchlist(ctx, accountID)
	if err != nil {
		return nil, domain.ExchangeSession{}, err
	}
	sess, err := s.GetSessionState(ctx)
	if err != nil {
		return nil, domain.ExchangeSession{}, err
	}
	ids := make([]string, 0, len(wl.Items))
	for _, it := range wl.Items {
		ids = append(ids, it.InstrumentID)
	}
	rawQuotes, err := adapters.RetrySafeRead(ctx, 2, s.readWait, func(c context.Context) ([]domain.QuoteView, error) {
		return s.market.ListQuotes(c, ids)
	})
	if err != nil {
		return nil, sess, err
	}
	now := s.Now()
	evaluated := make([]domain.QuoteView, 0, len(rawQuotes))
	for _, q := range rawQuotes {
		evaluated = append(evaluated, domain.EvaluateQuoteFreshness(q, now, s.cfg.FreshThreshold, s.cfg.StaleThreshold, sess))
	}
	s.metrics.RecordFreshnessSnapshot(evaluated)
	return evaluated, sess, nil
}

// GetPortfolio returns the normalized portfolio strictly scoped to accountID.
// Any holding or position belonging to a different account triggers an explicit isolation violation block.
func (s *TerminalService) GetPortfolio(ctx context.Context, accountID string) (domain.PortfolioView, error) {
	if _, err := s.portfolios.GetAccount(ctx, accountID); err != nil {
		return domain.PortfolioView{}, err
	}
	sess, err := s.GetSessionState(ctx)
	if err != nil {
		return domain.PortfolioView{}, err
	}
	pf, err := adapters.RetrySafeRead(ctx, 2, s.readWait, func(c context.Context) (domain.PortfolioView, error) {
		return s.portfolios.GetPortfolio(c, accountID)
	})
	if err != nil {
		return domain.PortfolioView{}, err
	}
	if pf.AccountID != accountID {
		s.metrics.RecordCorrectnessBlock("account_leak")
		return domain.PortfolioView{}, domain.NewError(domain.ErrForbiddenAccount, "portfolio account mismatch detected")
	}

	now := s.Now()
	var totalVal int64
	var totalPnl int64
	hasAllPrices := true

	cleanHoldings := make([]domain.Holding, 0, len(pf.Holdings))
	for _, h := range pf.Holdings {
		if h.AccountID != "" && h.AccountID != accountID {
			s.metrics.RecordCorrectnessBlock("account_leak")
			return domain.PortfolioView{}, domain.NewError(domain.ErrForbiddenAccount, "cross-account holding leakage blocked")
		}
		h.AccountID = accountID
		q, qerr := s.market.GetQuote(ctx, h.InstrumentID)
		if qerr == nil {
			q = domain.EvaluateQuoteFreshness(q, now, s.cfg.FreshThreshold, s.cfg.StaleThreshold, sess)
			h.QuoteFreshness = q.Freshness
			if q.LastTradedPricePaise != nil {
				ltp := *q.LastTradedPricePaise
				h.LastPricePaise = domain.Int64Ptr(ltp)
				qtyTotal := h.Quantity + h.T1Quantity
				mv, _ := domain.SafeMul(qtyTotal, ltp)
				cost, _ := domain.SafeMul(qtyTotal, h.AveragePricePaise)
				pnl := mv - cost
				h.MarketValuePaise = domain.Int64Ptr(mv)
				h.UnrealizedPnlPaise = domain.Int64Ptr(pnl)
				totalVal += mv
				totalPnl += pnl
			} else {
				hasAllPrices = false
			}
		} else {
			h.QuoteFreshness = domain.FreshnessUnknown
			hasAllPrices = false
		}
		cleanHoldings = append(cleanHoldings, h)
	}

	cleanPositions := make([]domain.Position, 0, len(pf.Positions))
	for _, pos := range pf.Positions {
		if pos.AccountID != "" && pos.AccountID != accountID {
			s.metrics.RecordCorrectnessBlock("account_leak")
			return domain.PortfolioView{}, domain.NewError(domain.ErrForbiddenAccount, "cross-account position leakage blocked")
		}
		pos.AccountID = accountID
		q, qerr := s.market.GetQuote(ctx, pos.InstrumentID)
		if qerr == nil {
			q = domain.EvaluateQuoteFreshness(q, now, s.cfg.FreshThreshold, s.cfg.StaleThreshold, sess)
			pos.QuoteFreshness = q.Freshness
			if q.LastTradedPricePaise != nil {
				ltp := *q.LastTradedPricePaise
				pos.LastPricePaise = domain.Int64Ptr(ltp)
				pnl, _ := domain.SafeMul(pos.NetQuantity, ltp-pos.AveragePricePaise)
				pos.UnrealizedPnlPaise = domain.Int64Ptr(pnl)
				totalPnl += pnl
			} else {
				hasAllPrices = false
			}
		} else {
			pos.QuoteFreshness = domain.FreshnessUnknown
			hasAllPrices = false
		}
		cleanPositions = append(cleanPositions, pos)
	}

	pf.SchemaVersion = domain.SchemaVersionV1
	pf.Holdings = cleanHoldings
	pf.Positions = cleanPositions
	if len(cleanHoldings) == 0 && len(cleanPositions) == 0 {
		pf.TotalHoldingsValuePaise = domain.Int64Ptr(0)
		pf.TotalUnrealizedPnlPaise = domain.Int64Ptr(0)
	} else if hasAllPrices {
		pf.TotalHoldingsValuePaise = domain.Int64Ptr(totalVal)
		pf.TotalUnrealizedPnlPaise = domain.Int64Ptr(totalPnl)
	} else {
		// Preserve unknown aggregate instead of fabricating zero.
		pf.TotalHoldingsValuePaise = nil
		pf.TotalUnrealizedPnlPaise = nil
		pf.Warnings = append(pf.Warnings, "one or more holdings/positions lack a current quote price; totals left unknown")
	}

	if pf.AvailableMarginPaise == nil {
		pf.Warnings = append(pf.Warnings, "available margin unavailable from source; preserved as unknown")
	}
	return pf, nil
}

// GetSnapshot returns the full account-scoped terminal snapshot (used on initial WS connect & reconnect).
func (s *TerminalService) GetSnapshot(ctx context.Context, accountID string) (domain.SnapshotPayload, error) {
	acct, err := s.portfolios.GetAccount(ctx, accountID)
	if err != nil {
		return domain.SnapshotPayload{}, err
	}
	wl, err := s.GetWatchlist(ctx, accountID)
	if err != nil {
		return domain.SnapshotPayload{}, err
	}
	quotes, sess, err := s.GetQuotesForAccount(ctx, accountID)
	if err != nil {
		return domain.SnapshotPayload{}, err
	}
	pf, err := s.GetPortfolio(ctx, accountID)
	if err != nil {
		return domain.SnapshotPayload{}, err
	}
	blotter, err := s.store.ListOrdersByAccount(ctx, accountID)
	if err != nil {
		return domain.SnapshotPayload{}, err
	}
	seq := s.snapSeq.Add(1)
	return domain.SnapshotPayload{
		SchemaVersion: domain.SchemaVersionV1,
		SnapshotID:    fmt.Sprintf("snap-%06d", seq),
		Sequence:      seq,
		GeneratedAt:   s.Now().Format(time.RFC3339),
		ExecutionMode: s.cfg.TradingMode,
		Account:       acct,
		Session:       sess,
		Watchlist:     wl,
		Quotes:        quotes,
		Portfolio:     pf,
		Blotter:       blotter,
	}, nil
}

// PreviewOrder validates tick/lot/product/circuit/freshness/margin/mode rules and persists a RiskPreview.
func (s *TerminalService) PreviewOrder(ctx context.Context, ticket domain.OrderTicket, correlationID string) (domain.RiskPreview, error) {
	now := s.Now()
	ticket.SchemaVersion = domain.SchemaVersionV1
	if ticket.TicketID == "" {
		ticket.TicketID = s.nextID("tkt")
	}
	ticket.CreatedAt = now.Format(time.RFC3339)
	ticket.Side = strings.ToUpper(strings.TrimSpace(ticket.Side))
	ticket.OrderType = strings.ToUpper(strings.TrimSpace(ticket.OrderType))
	ticket.Product = strings.ToUpper(strings.TrimSpace(ticket.Product))
	if ticket.ExecutionMode == "" {
		ticket.ExecutionMode = s.cfg.TradingMode
	}

	// Hard fail-closed guard on live writes.
	if ticket.ExecutionMode == domain.ModeLive || ticket.ExecutionMode == domain.ModeLiveReadOnly {
		s.metrics.RecordFailure(domain.ErrLiveWriteUnavailable)
		s.metrics.RecordCorrectnessBlock("live_write")
		s.recordAudit(ctx, ticket.AccountID, correlationID, "LIVE_WRITE_BLOCKED", "DENIED", domain.ErrLiveWriteUnavailable, map[string]string{
			"mode": string(ticket.ExecutionMode),
		})
		return domain.RiskPreview{}, domain.NewError(
			domain.ErrLiveWriteUnavailable,
			"live broker write execution is unavailable in this terminal; use fixture, paper, or opt-in Upstox sandbox",
		)
	}

	acct, err := s.portfolios.GetAccount(ctx, ticket.AccountID)
	if err != nil {
		return domain.RiskPreview{}, err
	}
	ticket.Broker = acct.Broker

	inst, err := s.market.GetInstrument(ctx, ticket.InstrumentID)
	if err != nil {
		return domain.RiskPreview{}, err
	}
	ticket.Exchange = inst.Exchange
	ticket.Symbol = inst.Symbol

	sess, err := s.GetSessionState(ctx)
	if err != nil {
		return domain.RiskPreview{}, err
	}
	rawQuote, err := s.market.GetQuote(ctx, ticket.InstrumentID)
	if err != nil {
		return domain.RiskPreview{}, err
	}
	quote := domain.EvaluateQuoteFreshness(rawQuote, now, s.cfg.FreshThreshold, s.cfg.StaleThreshold, sess)
	pf, err := s.GetPortfolio(ctx, ticket.AccountID)
	if err != nil {
		return domain.RiskPreview{}, err
	}
	sched, err := s.market.FeeSchedule(ctx)
	if err != nil {
		return domain.RiskPreview{}, err
	}

	checks := make([]domain.RiskCheckResult, 0, 10)
	var blocking []domain.DomainError
	var warnings []string

	addCheck := func(name string, passed bool, code domain.ErrorCode, msg, field string) {
		checks = append(checks, domain.RiskCheckResult{
			Name:    name,
			Passed:  passed,
			Code:    code,
			Message: msg,
		})
		if !passed {
			blocking = append(blocking, domain.DomainError{Code: code, Field: field, Message: msg})
		}
	}

	// 1. Execution mode capability check.
	if ticket.ExecutionMode == domain.ModeSandbox {
		if !acct.SandboxSupported || !strings.EqualFold(acct.Broker, "upstox") {
			s.metrics.RecordCorrectnessBlock("unsupported_sandbox")
			addCheck("execution_mode", false, domain.ErrUnsupportedCapability,
				fmt.Sprintf("broker %q does not support documented sandbox order placement", acct.Broker), "execution_mode")
		} else if !s.cfg.UpstoxSandboxEnabled {
			s.metrics.RecordCorrectnessBlock("unsupported_sandbox")
			addCheck("execution_mode", false, domain.ErrUnsupportedCapability,
				"Upstox sandbox mode requires UPSTOX_SANDBOX_ENABLED=true", "execution_mode")
		} else {
			addCheck("execution_mode", true, "", "Upstox sandbox execution permitted", "")
		}
	} else if ticket.ExecutionMode == domain.ModeFixture || ticket.ExecutionMode == domain.ModePaper {
		addCheck("execution_mode", true, "", fmt.Sprintf("%s mode permitted (non-live)", ticket.ExecutionMode), "")
	} else {
		addCheck("execution_mode", false, domain.ErrInvalidInput, "unsupported execution mode", "execution_mode")
	}

	// 2. Side & OrderType validation.
	if ticket.Side != "BUY" && ticket.Side != "SELL" {
		addCheck("side", false, domain.ErrValidationFailed, "side must be BUY or SELL", "side")
	} else {
		addCheck("side", true, "", "valid order side", "")
	}
	if ticket.OrderType != "LIMIT" && ticket.OrderType != "MARKET" {
		addCheck("order_type", false, domain.ErrValidationFailed, "order_type must be LIMIT or MARKET", "order_type")
	} else {
		addCheck("order_type", true, "", "valid order type", "")
	}

	// 3. Product eligibility.
	if !inst.SupportsProduct(ticket.Product) {
		addCheck("product_eligibility", false, domain.ErrValidationFailed,
			fmt.Sprintf("product %q is not permitted for %s (allowed: %v)", ticket.Product, inst.InstrumentID, inst.AllowedProducts), "product")
	} else {
		addCheck("product_eligibility", true, "", fmt.Sprintf("product %s supported on %s", ticket.Product, inst.Exchange), "")
	}

	// 4. Lot size & max quantity.
	maxQty := s.market.MaxOrderQuantity()
	if ticket.Quantity <= 0 {
		addCheck("lot_size", false, domain.ErrValidationFailed, "quantity must be positive", "quantity")
	} else if inst.LotSize > 0 && ticket.Quantity%inst.LotSize != 0 {
		addCheck("lot_size", false, domain.ErrValidationFailed,
			fmt.Sprintf("quantity %d must be a multiple of lot size %d", ticket.Quantity, inst.LotSize), "quantity")
	} else if ticket.Quantity > maxQty {
		addCheck("lot_size", false, domain.ErrRiskCheckFailed,
			fmt.Sprintf("quantity %d exceeds single-order cap %d", ticket.Quantity, maxQty), "quantity")
	} else {
		addCheck("lot_size", true, "", fmt.Sprintf("quantity %d conforms to lot size %d", ticket.Quantity, inst.LotSize), "")
	}

	// 5. Quote freshness check — stale or unknown quote disables price-dependent paper action!
	if !quote.PriceDependentActionsEnabled {
		s.metrics.RecordFailure(domain.ErrStaleInput)
		s.metrics.RecordCorrectnessBlock("stale_quote")
		s.recordAudit(ctx, ticket.AccountID, correlationID, "STALE_QUOTE_BLOCKED", "DENIED", domain.ErrStaleInput, map[string]string{
			"instrument_id": ticket.InstrumentID,
			"freshness":     string(quote.Freshness),
			"reason":        quote.StaleReason,
		})
		addCheck("quote_freshness", false, domain.ErrStaleInput,
			fmt.Sprintf("quote is %s (%s); price-dependent paper actions are disabled", quote.Freshness, quote.StaleReason), "instrument_id")
	} else {
		if quote.Freshness == domain.FreshnessDelayed {
			warnings = append(warnings, quote.StaleReason)
		}
		addCheck("quote_freshness", true, "", fmt.Sprintf("quote freshness is %s", quote.Freshness), "")
	}

	// 6. Exchange session warning/check.
	if !sess.AcceptsOrders {
		warnings = append(warnings, fmt.Sprintf("exchange session is %s (%s)", sess.State, sess.Reason))
	}

	// 7. Reference price, tick size, and circuit bounds.
	var refPrice *int64
	if ticket.OrderType == "LIMIT" {
		if ticket.LimitPricePaise == nil || *ticket.LimitPricePaise <= 0 {
			addCheck("tick_size", false, domain.ErrValidationFailed, "limit_price_paise is required for LIMIT orders", "limit_price_paise")
		} else {
			lp := *ticket.LimitPricePaise
			refPrice = domain.Int64Ptr(lp)
			if inst.TickSizePaise > 0 && lp%inst.TickSizePaise != 0 {
				addCheck("tick_size", false, domain.ErrValidationFailed,
					fmt.Sprintf("limit price %d paise is not aligned to tick size %d paise", lp, inst.TickSizePaise), "limit_price_paise")
			} else {
				addCheck("tick_size", true, "", fmt.Sprintf("price aligned to %d paise tick", inst.TickSizePaise), "")
			}
			if lp < inst.LowerCircuitPaise || lp > inst.UpperCircuitPaise {
				addCheck("circuit_bounds", false, domain.ErrRiskCheckFailed,
					fmt.Sprintf("limit price %d paise outside circuit band [%d, %d]", lp, inst.LowerCircuitPaise, inst.UpperCircuitPaise), "limit_price_paise")
			} else {
				addCheck("circuit_bounds", true, "", "limit price within exchange circuit limits", "")
			}
		}
	} else if ticket.OrderType == "MARKET" {
		if quote.LastTradedPricePaise != nil {
			refPrice = domain.Int64Ptr(*quote.LastTradedPricePaise)
			addCheck("tick_size", true, "", "market order priced against live LTP reference", "")
		} else {
			addCheck("tick_size", false, domain.ErrStaleInput, "market order requires known reference LTP", "order_type")
		}
	}

	// 8. Exact paise cost, margin, and holdings sufficiency.
	var grossPtr, marginPtr, postMarginPtr, netOrderPtr *int64
	var chargesPtr *domain.ChargeBreakdown
	if refPrice != nil && ticket.Quantity > 0 {
		gross, mulErr := domain.SafeMul(*refPrice, ticket.Quantity)
		if mulErr != nil {
			addCheck("notional_overflow", false, domain.ErrValidationFailed, mulErr.Error(), "quantity")
		} else {
			grossPtr = domain.Int64Ptr(gross)
			ch := domain.CalculateCharges(gross, inst.Exchange, ticket.Side, ticket.Product, sched)
			chargesPtr = &ch
			marginReq := domain.CalculateMarginRequiredPaise(gross, ticket.Side, ticket.Product, sched)
			marginPtr = domain.Int64Ptr(marginReq)

			netVal := gross + ch.TotalChargesPaise
			if ticket.Side == "SELL" {
				netVal = gross - ch.TotalChargesPaise
			}
			netOrderPtr = domain.Int64Ptr(netVal)

			// Holdings check for CNC SELL.
			if ticket.Product == "CNC" && ticket.Side == "SELL" {
				var held int64
				for _, h := range pf.Holdings {
					if h.InstrumentID == ticket.InstrumentID {
						held += h.Quantity
					}
				}
				if ticket.Quantity > held {
					addCheck("holdings_check", false, domain.ErrRiskCheckFailed,
						fmt.Sprintf("insufficient settled holdings: requested %d, available %d", ticket.Quantity, held), "quantity")
				} else {
					addCheck("holdings_check", true, "", fmt.Sprintf("settled holdings sufficient (%d available)", held), "")
				}
			}

			// Margin sufficiency check.
			totalCashNeeded := marginReq + ch.TotalChargesPaise
			if marginReq == 0 && ticket.Side == "SELL" {
				totalCashNeeded = 0
			}
			if pf.AvailableMarginPaise == nil {
				addCheck("margin_sufficiency", false, domain.ErrRiskCheckFailed,
					"available margin is unknown from source; failing closed", "account_id")
			} else if totalCashNeeded > *pf.AvailableMarginPaise {
				post := *pf.AvailableMarginPaise - totalCashNeeded
				postMarginPtr = domain.Int64Ptr(post)
				addCheck("margin_sufficiency", false, domain.ErrRiskCheckFailed,
					fmt.Sprintf("required margin+charges %d paise exceeds available margin %d paise", totalCashNeeded, *pf.AvailableMarginPaise), "quantity")
			} else {
				post := *pf.AvailableMarginPaise - totalCashNeeded
				postMarginPtr = domain.Int64Ptr(post)
				addCheck("margin_sufficiency", true, "", "margin sufficient for paper order", "")
			}
		}
	}

	preview := domain.RiskPreview{
		SchemaVersion:        domain.SchemaVersionV1,
		PreviewID:            s.nextID("prv"),
		AccountID:            ticket.AccountID,
		TicketHash:           domain.CanonicalTicketHash(ticket),
		Ticket:               ticket,
		QuoteAsOf:            quote.AsOf,
		QuoteFreshness:       quote.Freshness,
		ReferencePricePaise:  refPrice,
		GrossValuePaise:      grossPtr,
		Charges:              chargesPtr,
		MarginRequiredPaise:  marginPtr,
		AvailableMarginPaise: pf.AvailableMarginPaise,
		PostTradeMarginPaise: postMarginPtr,
		NetOrderValuePaise:   netOrderPtr,
		RiskChecks:           checks,
		ApprovalEligible:     len(blocking) == 0,
		BlockingErrors:       blocking,
		Warnings:             warnings,
		ExpiresAt:            now.Add(s.cfg.ApprovalTTL).Format(time.RFC3339),
		CreatedAt:            now.Format(time.RFC3339),
		Provenance: domain.Provenance{
			Source:   "cross-broker-portfolio-risk/preview-engine",
			FeedMode: string(ticket.ExecutionMode),
			Sequence: quote.Provenance.Sequence,
		},
	}

	if err := s.store.SavePreview(ctx, preview); err != nil {
		return domain.RiskPreview{}, err
	}
	outcome := "ALLOWED"
	var firstCode domain.ErrorCode
	if !preview.ApprovalEligible {
		outcome = "DENIED"
		firstCode = blocking[0].Code
	}
	s.recordAudit(ctx, ticket.AccountID, correlationID, "PREVIEW_CREATED", outcome, firstCode, map[string]string{
		"preview_id":    preview.PreviewID,
		"instrument_id": ticket.InstrumentID,
		"eligible":      fmt.Sprintf("%t", preview.ApprovalEligible),
	})
	return preview, nil
}

// ApprovePreview issues a cryptographically sealed ApprovalReceipt locking the preview's exact terms.
func (s *TerminalService) ApprovePreview(ctx context.Context, previewID, accountID, approvedBy, correlationID string) (domain.ApprovalReceipt, error) {
	prev, err := s.store.GetPreview(ctx, previewID)
	if err != nil {
		return domain.ApprovalReceipt{}, err
	}
	if prev.AccountID != accountID {
		s.metrics.RecordCorrectnessBlock("account_leak")
		return domain.ApprovalReceipt{}, domain.NewError(domain.ErrForbiddenAccount, "preview does not belong to active account")
	}
	if !prev.ApprovalEligible {
		code := domain.ErrRiskCheckFailed
		if len(prev.BlockingErrors) > 0 {
			code = prev.BlockingErrors[0].Code
		}
		return domain.ApprovalReceipt{}, domain.NewError(code, "cannot approve preview with blocking errors")
	}
	now := s.Now()
	exp, err := time.Parse(time.RFC3339, prev.ExpiresAt)
	if err != nil || now.After(exp) {
		return domain.ApprovalReceipt{}, domain.NewError(domain.ErrApprovalExpired, "risk preview has expired; regenerate preview")
	}
	if prev.ReferencePricePaise == nil || prev.MarginRequiredPaise == nil || prev.Charges == nil {
		return domain.ApprovalReceipt{}, domain.NewError(domain.ErrRiskCheckFailed, "incomplete preview valuation")
	}
	if approvedBy == "" {
		approvedBy = "terminal-operator"
	}

	digest := domain.ComputeApprovalDigest(
		[]byte(s.cfg.HMACSecret),
		prev.PreviewID,
		prev.AccountID,
		prev.TicketHash,
		*prev.ReferencePricePaise,
		*prev.MarginRequiredPaise,
		prev.Charges.TotalChargesPaise,
		prev.Ticket.ExecutionMode,
		prev.ExpiresAt,
	)

	receipt := domain.ApprovalReceipt{
		SchemaVersion:       domain.SchemaVersionV1,
		ReceiptID:           s.nextID("rcpt"),
		PreviewID:           prev.PreviewID,
		AccountID:           prev.AccountID,
		TicketHash:          prev.TicketHash,
		PreviewDigest:       digest,
		ReferencePricePaise: *prev.ReferencePricePaise,
		MarginRequiredPaise: *prev.MarginRequiredPaise,
		TotalChargesPaise:   prev.Charges.TotalChargesPaise,
		ExecutionMode:       prev.Ticket.ExecutionMode,
		ApprovedBy:          approvedBy,
		ApprovedAt:          now.Format(time.RFC3339),
		ExpiresAt:           prev.ExpiresAt,
		Used:                false,
		ImmutableTerms:      prev.Ticket,
	}

	if err := s.store.SaveReceipt(ctx, receipt); err != nil {
		return domain.ApprovalReceipt{}, err
	}
	s.recordAudit(ctx, accountID, correlationID, "PREVIEW_APPROVED", "ALLOWED", "", map[string]string{
		"preview_id": prev.PreviewID,
		"receipt_id": receipt.ReceiptID,
	})
	return receipt, nil
}

// SubmitOrder validates an ApprovalReceipt against the submitted OrderTicket and dispatches paper/sandbox execution.
// Any post-approval term mutation fails closed with ErrPreviewTermsMutated.
func (s *TerminalService) SubmitOrder(ctx context.Context, receiptID string, submitted domain.OrderTicket, correlationID string) (domain.OrderBlotterEntry, error) {
	// Immediate live-write guard even before looking up receipts.
	if submitted.ExecutionMode == domain.ModeLive || submitted.ExecutionMode == domain.ModeLiveReadOnly {
		s.metrics.RecordFailure(domain.ErrLiveWriteUnavailable)
		s.metrics.RecordCorrectnessBlock("live_write")
		s.recordAudit(ctx, submitted.AccountID, correlationID, "LIVE_WRITE_BLOCKED", "DENIED", domain.ErrLiveWriteUnavailable, map[string]string{
			"mode": string(submitted.ExecutionMode),
		})
		return domain.OrderBlotterEntry{}, domain.NewError(
			domain.ErrLiveWriteUnavailable,
			"live broker write execution is unavailable in this terminal",
		)
	}

	receipt, err := s.store.GetReceipt(ctx, receiptID)
	if err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	if receipt.AccountID != submitted.AccountID {
		s.metrics.RecordFailure(domain.ErrForbiddenAccount)
		s.metrics.RecordCorrectnessBlock("account_leak")
		s.recordAudit(ctx, submitted.AccountID, correlationID, "ORDER_REJECTED", "DENIED", domain.ErrForbiddenAccount, map[string]string{
			"receipt_id": receiptID,
		})
		return domain.OrderBlotterEntry{}, domain.NewError(domain.ErrForbiddenAccount, "approval receipt belongs to another account")
	}
	if !domain.VerifyApprovalDigest([]byte(s.cfg.HMACSecret), receipt) {
		s.metrics.RecordFailure(domain.ErrPreviewTermsMutated)
		s.metrics.RecordCorrectnessBlock("term_mutation")
		s.recordAudit(ctx, submitted.AccountID, correlationID, "MUTATION_BLOCKED", "DENIED", domain.ErrPreviewTermsMutated, map[string]string{
			"receipt_id": receiptID,
			"reason":     "seal_verification_failed",
		})
		return domain.OrderBlotterEntry{}, domain.NewError(domain.ErrPreviewTermsMutated, "approval receipt cryptographic seal failed verification")
	}
	if receipt.Used {
		s.metrics.RecordFailure(domain.ErrApprovalAlreadyUsed)
		return domain.OrderBlotterEntry{}, domain.NewError(domain.ErrApprovalAlreadyUsed, "approval receipt has already been used")
	}

	now := s.Now()
	exp, err := time.Parse(time.RFC3339, receipt.ExpiresAt)
	if err != nil || now.After(exp) {
		s.metrics.RecordFailure(domain.ErrApprovalExpired)
		return domain.OrderBlotterEntry{}, domain.NewError(domain.ErrApprovalExpired, "approval receipt expired before submission")
	}

	// Normalize submitted ticket fields identically to preview before comparing canonical hash.
	submitted.Side = strings.ToUpper(strings.TrimSpace(submitted.Side))
	submitted.OrderType = strings.ToUpper(strings.TrimSpace(submitted.OrderType))
	submitted.Product = strings.ToUpper(strings.TrimSpace(submitted.Product))
	if submitted.Broker == "" {
		submitted.Broker = receipt.ImmutableTerms.Broker
	}
	if submitted.Exchange == "" {
		submitted.Exchange = receipt.ImmutableTerms.Exchange
	}
	if submitted.Symbol == "" {
		submitted.Symbol = receipt.ImmutableTerms.Symbol
	}
	if submitted.ExecutionMode == "" {
		submitted.ExecutionMode = receipt.ImmutableTerms.ExecutionMode
	}

	submittedHash := domain.CanonicalTicketHash(submitted)
	if submittedHash != receipt.TicketHash {
		s.metrics.RecordFailure(domain.ErrPreviewTermsMutated)
		s.metrics.RecordCorrectnessBlock("term_mutation")
		s.recordAudit(ctx, submitted.AccountID, correlationID, "MUTATION_BLOCKED", "DENIED", domain.ErrPreviewTermsMutated, map[string]string{
			"receipt_id": receiptID,
			"preview_id": receipt.PreviewID,
		})
		return domain.OrderBlotterEntry{}, domain.NewError(
			domain.ErrPreviewTermsMutated,
			"submitted order terms differ from approved RiskPreview; re-run preview and approval",
		)
	}

	// Re-verify quote freshness at submission time so a quote that went stale after approval still blocks!
	sess, err := s.GetSessionState(ctx)
	if err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	rawQuote, err := s.market.GetQuote(ctx, receipt.ImmutableTerms.InstrumentID)
	if err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	quote := domain.EvaluateQuoteFreshness(rawQuote, now, s.cfg.FreshThreshold, s.cfg.StaleThreshold, sess)
	if !quote.PriceDependentActionsEnabled {
		s.metrics.RecordFailure(domain.ErrStaleInput)
		s.metrics.RecordCorrectnessBlock("stale_quote")
		s.recordAudit(ctx, receipt.AccountID, correlationID, "STALE_QUOTE_BLOCKED", "DENIED", domain.ErrStaleInput, map[string]string{
			"receipt_id":    receiptID,
			"instrument_id": receipt.ImmutableTerms.InstrumentID,
			"freshness":     string(quote.Freshness),
		})
		return domain.OrderBlotterEntry{}, domain.NewError(
			domain.ErrStaleInput,
			fmt.Sprintf("quote became %s before submission (%s); paper order blocked", quote.Freshness, quote.StaleReason),
		)
	}

	acct, err := s.portfolios.GetAccount(ctx, receipt.AccountID)
	if err != nil {
		return domain.OrderBlotterEntry{}, err
	}

	// Atomically consume receipt BEFORE dispatch so ambiguous writes are never retried blindly.
	if err := s.store.MarkReceiptUsed(ctx, receiptID); err != nil {
		return domain.OrderBlotterEntry{}, err
	}

	dispatchRes, err := s.executor.Submit(ctx, acct, receipt, correlationID)
	if err != nil {
		if derr, ok := err.(*domain.DomainError); ok {
			s.metrics.RecordFailure(derr.Code)
			s.recordAudit(ctx, receipt.AccountID, correlationID, "ORDER_REJECTED", "DENIED", derr.Code, map[string]string{
				"receipt_id": receiptID,
				"reason":     derr.Message,
			})
		}
		return domain.OrderBlotterEntry{}, err
	}

	entry := domain.OrderBlotterEntry{
		SchemaVersion:      domain.SchemaVersionV1,
		OrderID:            s.nextID("ord"),
		ReceiptID:          receipt.ReceiptID,
		PreviewID:          receipt.PreviewID,
		AccountID:          receipt.AccountID,
		Broker:             acct.Broker,
		InstrumentID:       receipt.ImmutableTerms.InstrumentID,
		Exchange:           receipt.ImmutableTerms.Exchange,
		Symbol:             receipt.ImmutableTerms.Symbol,
		Side:               receipt.ImmutableTerms.Side,
		OrderType:          receipt.ImmutableTerms.OrderType,
		Product:            receipt.ImmutableTerms.Product,
		Quantity:           receipt.ImmutableTerms.Quantity,
		LimitPricePaise:    receipt.ImmutableTerms.LimitPricePaise,
		ReferencePaise:     receipt.ReferencePricePaise,
		FilledQuantity:     dispatchRes.FilledQuantity,
		AvgFillPricePaise:  dispatchRes.AvgFillPricePaise,
		Status:             dispatchRes.Status,
		ExecutionMode:      receipt.ExecutionMode,
		PaperOnly:          true,
		SandboxEndpoint:    dispatchRes.SandboxEndpoint,
		BrokerOrderRef:     dispatchRes.BrokerOrderRef,
		TotalChargesPaise:  receipt.TotalChargesPaise,
		MarginBlockedPaise: receipt.MarginRequiredPaise,
		CreatedAt:          now.Format(time.RFC3339),
		UpdatedAt:          now.Format(time.RFC3339),
		Provenance:         dispatchRes.Provenance,
		CorrelationID:      correlationID,
	}

	if err := s.store.SaveOrder(ctx, entry); err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	s.recordAudit(ctx, receipt.AccountID, correlationID, "ORDER_SUBMITTED", "ALLOWED", "", map[string]string{
		"order_id":      entry.OrderID,
		"receipt_id":    receipt.ReceiptID,
		"mode":          string(entry.ExecutionMode),
		"status":        string(entry.Status),
		"instrument_id": entry.InstrumentID,
	})
	s.emit(domain.WSMessage{
		SchemaVersion: domain.SchemaVersionV1,
		Type:          "blotter_update",
		Sequence:      s.snapSeq.Add(1),
		SentAt:        now.Format(time.RFC3339),
		AccountID:     entry.AccountID,
		Payload:       entry,
	})
	return entry, nil
}

// CancelOrder cancels an open paper/fixture/sandbox order scoped to accountID.
func (s *TerminalService) CancelOrder(ctx context.Context, accountID, orderID, correlationID string) (domain.OrderBlotterEntry, error) {
	ord, err := s.store.GetOrder(ctx, orderID)
	if err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	if ord.AccountID != accountID {
		s.metrics.RecordCorrectnessBlock("account_leak")
		return domain.OrderBlotterEntry{}, domain.NewError(domain.ErrForbiddenAccount, "order does not belong to active account")
	}
	if ord.Status == domain.OrderFilled || ord.Status == domain.OrderCanceled || ord.Status == domain.OrderRejected {
		return domain.OrderBlotterEntry{}, domain.NewError(domain.ErrValidationFailed, fmt.Sprintf("order in state %s cannot be canceled", ord.Status))
	}
	acct, err := s.portfolios.GetAccount(ctx, accountID)
	if err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	if err := s.executor.Cancel(ctx, acct, ord, correlationID); err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	now := s.Now()
	ord.Status = domain.OrderCanceled
	ord.UpdatedAt = now.Format(time.RFC3339)
	if err := s.store.SaveOrder(ctx, ord); err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	s.recordAudit(ctx, accountID, correlationID, "ORDER_CANCELED", "ALLOWED", "", map[string]string{
		"order_id": ord.OrderID,
	})
	s.emit(domain.WSMessage{
		SchemaVersion: domain.SchemaVersionV1,
		Type:          "blotter_update",
		Sequence:      s.snapSeq.Add(1),
		SentAt:        now.Format(time.RFC3339),
		AccountID:     ord.AccountID,
		Payload:       ord,
	})
	return ord, nil
}

func (s *TerminalService) ListBlotter(ctx context.Context, accountID string) ([]domain.OrderBlotterEntry, error) {
	if _, err := s.portfolios.GetAccount(ctx, accountID); err != nil {
		return nil, err
	}
	return s.store.ListOrdersByAccount(ctx, accountID)
}

func (s *TerminalService) ListAudit(ctx context.Context, accountID string) ([]domain.AuditEvent, error) {
	if accountID != "" {
		if _, err := s.portfolios.GetAccount(ctx, accountID); err != nil {
			return nil, err
		}
	}
	return s.store.ListAuditByAccount(ctx, accountID)
}

// BroadcastQuote evaluates a newly received synthetic quote and emits it to connected WebSocket clients.
func (s *TerminalService) BroadcastQuote(ctx context.Context, q domain.QuoteView) (domain.QuoteView, error) {
	sess, err := s.GetSessionState(ctx)
	if err != nil {
		return domain.QuoteView{}, err
	}
	now := s.Now()
	eval := domain.EvaluateQuoteFreshness(q, now, s.cfg.FreshThreshold, s.cfg.StaleThreshold, sess)
	s.emit(domain.WSMessage{
		SchemaVersion: domain.SchemaVersionV1,
		Type:          "quote_update",
		Sequence:      s.snapSeq.Add(1),
		SentAt:        now.Format(time.RFC3339),
		Payload:       eval,
	})
	return eval, nil
}

func (s *TerminalService) recordAudit(ctx context.Context, accountID, correlationID, action, outcome string, code domain.ErrorCode, details map[string]string) {
	if correlationID == "" {
		correlationID = s.nextID("corr")
	}
	ev := domain.AuditEvent{
		SchemaVersion: domain.SchemaVersionV1,
		EventID:       s.nextID("aud"),
		Timestamp:     s.Now().Format(time.RFC3339),
		CorrelationID: correlationID,
		AccountID:     accountID,
		AccountRef:    domain.RedactAccountRef(accountID),
		Action:        action,
		Outcome:       outcome,
		ErrorCode:     code,
		Details:       details,
	}
	_, _ = s.store.AppendAudit(ctx, ev)
	s.metrics.Log("info", action, correlationID, accountID, details)
}
