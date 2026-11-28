package domain

import (
	"fmt"
	"strings"
	"time"
)

// ValidateExecutionMode enforces the shared engineering contract: no live execution mode.
func ValidateExecutionMode(mode ExecutionMode) *RouterError {
	switch mode {
	case ModeFixture, ModePaper, ModeSandbox, ModeLiveReadOnly:
		return nil
	default:
		return NewError(ErrUnsupportedMode, fmt.Sprintf("execution_mode %q is not permitted (allowed: fixture, paper, sandbox, live_read_only)", mode))
	}
}

// ValidateWeights checks that all weights are non-negative and sum to 10000 bps.
func ValidateWeights(w ScoreWeights) *RouterError {
	if w.CostBps < 0 || w.SpreadBps < 0 || w.LatencyBps < 0 || w.MarginBps < 0 || w.HealthBps < 0 {
		return NewError(ErrInvalidInput, "score weights must be non-negative")
	}
	sum := w.CostBps + w.SpreadBps + w.LatencyBps + w.MarginBps + w.HealthBps
	if sum != 10000 {
		return NewError(ErrInvalidInput, fmt.Sprintf("score weights must sum to 10000 bps, got %d", sum))
	}
	return nil
}

// ValidateRouteRequest validates schema version, identifiers, instrument units, prices, timestamps and mode.
func ValidateRouteRequest(req RouteRequest) (time.Time, *RouterError) {
	if req.SchemaVersion != SchemaVersionV1 {
		return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("unsupported schema_version %q (expected %q)", req.SchemaVersion, SchemaVersionV1))
	}
	if strings.TrimSpace(req.RequestID) == "" {
		return time.Time{}, NewError(ErrInvalidInput, "request_id is required")
	}
	if strings.TrimSpace(req.CorrelationID) == "" {
		return time.Time{}, NewError(ErrInvalidInput, "correlation_id is required")
	}
	if strings.TrimSpace(req.ClientOrderID) == "" {
		return time.Time{}, NewError(ErrInvalidInput, "client_order_id is required")
	}
	if err := ValidateExecutionMode(req.ExecutionMode); err != nil {
		return time.Time{}, err
	}
	if strings.TrimSpace(req.Instrument.Symbol) == "" {
		return time.Time{}, NewError(ErrInvalidInput, "instrument.symbol is required")
	}
	switch req.Instrument.Segment {
	case SegmentEQCash, SegmentFOOpt, SegmentFOFut:
	default:
		return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("invalid segment %q", req.Instrument.Segment))
	}
	if len(req.Instrument.AllowedVenues) == 0 {
		return time.Time{}, NewError(ErrInvalidInput, "instrument.allowed_venues must not be empty")
	}
	for _, v := range req.Instrument.AllowedVenues {
		if v != VenueNSE && v != VenueBSE {
			return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("invalid venue %q", v))
		}
	}
	if req.Instrument.LotSize <= 0 {
		return time.Time{}, NewError(ErrInvalidInput, "instrument.lot_size must be positive")
	}
	if req.Instrument.TickSizePaise <= 0 {
		return time.Time{}, NewError(ErrInvalidInput, "instrument.tick_size_paise must be positive")
	}
	if req.Side != SideBuy && req.Side != SideSell {
		return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("invalid side %q", req.Side))
	}
	if req.Quantity <= 0 {
		return time.Time{}, NewError(ErrInvalidInput, "quantity must be positive")
	}
	if req.Quantity%req.Instrument.LotSize != 0 {
		return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("quantity %d is not a multiple of lot_size %d", req.Quantity, req.Instrument.LotSize))
	}
	if req.OrderType != OrderTypeLimit && req.OrderType != OrderTypeMarket {
		return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("invalid order_type %q", req.OrderType))
	}
	if req.Product != ProductCNC && req.Product != ProductMIS && req.Product != ProductNRML {
		return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("invalid product %q", req.Product))
	}
	if req.OrderType == OrderTypeLimit {
		if req.LimitPricePaise == nil {
			return time.Time{}, NewError(ErrInvalidInput, "limit_price_paise is required for LIMIT orders")
		}
		if *req.LimitPricePaise <= 0 {
			return time.Time{}, NewError(ErrInvalidInput, "limit_price_paise must be positive")
		}
		if *req.LimitPricePaise%req.Instrument.TickSizePaise != 0 {
			return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("limit_price_paise %d is not aligned to tick_size_paise %d", *req.LimitPricePaise, req.Instrument.TickSizePaise))
		}
	}
	if req.MaxQuoteAgeMs <= 0 {
		return time.Time{}, NewError(ErrInvalidInput, "max_quote_age_ms must be positive")
	}
	if req.MinHealthScoreBps < 0 || req.MinHealthScoreBps > 10000 {
		return time.Time{}, NewError(ErrInvalidInput, "min_health_score_bps must be between 0 and 10000")
	}
	evalTime, err := time.Parse(time.RFC3339Nano, req.EvaluationTimeUTC)
	if err != nil {
		return time.Time{}, NewError(ErrInvalidInput, fmt.Sprintf("invalid evaluation_time_utc %q: must be RFC3339 UTC", req.EvaluationTimeUTC))
	}
	if req.Weights != nil {
		if wErr := ValidateWeights(*req.Weights); wErr != nil {
			return time.Time{}, wErr
		}
	}
	return evalTime.UTC(), nil
}
