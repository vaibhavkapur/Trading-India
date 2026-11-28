package eligibility

import (
	"fmt"

	"trading-india/smart-order-router/internal/domain"
)

// EstimateRequiredMarginPaise computes deterministic margin requirements in paise
// based on Indian cash-equity (CNC 100%, MIS 20% = 5x leverage cap) and F&O option buyer (100% premium) rules.
func EstimateRequiredMarginPaise(req domain.RouteRequest, referencePricePaise int64) int64 {
	notional := referencePricePaise * req.Quantity
	switch req.Instrument.Segment {
	case domain.SegmentEQCash:
		if req.Product == domain.ProductMIS {
			// SEBI peak margin rule: minimum 20% VaR+ELM floor for intraday equities
			return domain.MulDivRound(notional, 2000, 10000)
		}
		// CNC buy requires 100% cash; CNC sell of holdings modeled conservatively at 20% collateral buffer for routing headroom
		if req.Side == domain.SideSell {
			return domain.MulDivRound(notional, 2000, 10000)
		}
		return notional
	case domain.SegmentFOOpt:
		if req.Side == domain.SideBuy {
			return notional // 100% option premium upfront
		}
		// Conservative synthetic short-option SPAN+Exposure proxy (4x premium floor)
		return notional * 4
	default:
		// Futures conservative proxy: 25% of notional
		return domain.MulDivRound(notional, 2500, 10000)
	}
}

// CheckAccountVenue evaluates M1 account, venue, mode, capability, entitlement, and rate-limit eligibility.
// Margin is checked once quote reference price is joined (or immediately for UNKNOWN margin).
func CheckAccountVenue(
	req domain.RouteRequest,
	acct domain.BrokerAccount,
	venue domain.Venue,
	entityLimit *domain.EntityRateLimit,
) domain.EligibilityDecision {
	dec := domain.EligibilityDecision{
		Broker:       acct.Broker,
		AccountAlias: acct.AccountAlias,
		Venue:        venue,
		Eligible:     true,
	}
	reject := func(code domain.ErrorCode, reason string) {
		dec.Eligible = false
		dec.RejectionCodes = append(dec.RejectionCodes, code)
		dec.Reasons = append(dec.Reasons, reason)
	}

	// 1. Account status & read-only guard
	if acct.Status != domain.AccountActive {
		reject(domain.ErrPermissionDenied, fmt.Sprintf("account status is %s (must be ACTIVE)", acct.Status))
	}
	if !acct.EntitlementVerified {
		reject(domain.ErrPermissionDenied, "broker API entitlement is not verified")
	}
	if !acct.StaticIPConfigured {
		reject(domain.ErrPermissionDenied, "broker static IP registration is not verified")
	}

	// 2. Execution mode capability boundary
	if !containsMode(acct.SupportedModes, req.ExecutionMode) {
		reject(domain.ErrUnsupportedMode, fmt.Sprintf("broker %s does not support execution mode %s", acct.Broker, req.ExecutionMode))
	}

	// 3. Per-segment, venue, product, and order-type capabilities
	if !containsSegment(acct.SupportedSegments, req.Instrument.Segment) {
		reject(domain.ErrMissingCapability, fmt.Sprintf("broker %s account %s does not support segment %s", acct.Broker, acct.AccountAlias, req.Instrument.Segment))
	}
	if !containsVenue(acct.SupportedVenues, venue) {
		reject(domain.ErrMissingCapability, fmt.Sprintf("broker %s account %s does not support venue %s", acct.Broker, acct.AccountAlias, venue))
	}
	if !containsProduct(acct.SupportedProducts, req.Product) {
		reject(domain.ErrMissingCapability, fmt.Sprintf("broker %s account %s does not support product %s", acct.Broker, acct.AccountAlias, req.Product))
	}
	if !containsOrderType(acct.SupportedOrderTypes, req.OrderType) {
		reject(domain.ErrMissingCapability, fmt.Sprintf("broker %s account %s does not support order type %s", acct.Broker, acct.AccountAlias, req.OrderType))
	}

	// 4. Unknown margin must NOT be coerced to zero
	if acct.AvailableMarginPaise == nil {
		reject(domain.ErrUnknownValue, "available_margin_paise is unknown (null)")
	} else if *acct.AvailableMarginPaise < 0 {
		reject(domain.ErrInvalidInput, "available_margin_paise cannot be negative")
	}

	// 5. Rate-limit enforcement: BOTH per-account AND global cross-broker entity cap.
	// A routing policy must never evade entity/SEBI order-rate limits by routing around a busy broker.
	if entityLimit != nil {
		if entityLimit.MaxOrdersPerWindow <= 0 {
			reject(domain.ErrInvalidInput, "entity rate limit max_orders_per_window must be positive")
		} else if entityLimit.CurrentCount >= entityLimit.MaxOrdersPerWindow {
			reject(
				domain.ErrRateLimitEvasionBlocked,
				fmt.Sprintf("global entity rate limit exhausted (%d/%d in %ds window); cross-broker routing cannot evade entity cap",
					entityLimit.CurrentCount, entityLimit.MaxOrdersPerWindow, entityLimit.WindowSeconds),
			)
		}
	}
	if acct.RateLimit.MaxOrdersPerWindow <= 0 {
		reject(domain.ErrInvalidInput, "account rate limit max_orders_per_window must be positive")
	} else if acct.RateLimit.CurrentCount >= acct.RateLimit.MaxOrdersPerWindow {
		reject(
			domain.ErrRateLimitExceeded,
			fmt.Sprintf("broker %s account %s rate limit exhausted (%d/%d in %ds window)",
				acct.Broker, acct.AccountAlias, acct.RateLimit.CurrentCount, acct.RateLimit.MaxOrdersPerWindow, acct.RateLimit.WindowSeconds),
		)
	}

	return dec
}

func containsMode(list []domain.ExecutionMode, target domain.ExecutionMode) bool {
	for _, item := range list {
		if item == target {
			return true
		}
	}
	return false
}

func containsSegment(list []domain.Segment, target domain.Segment) bool {
	for _, item := range list {
		if item == target {
			return true
		}
	}
	return false
}

func containsVenue(list []domain.Venue, target domain.Venue) bool {
	for _, item := range list {
		if item == target {
			return true
		}
	}
	return false
}

func containsProduct(list []domain.Product, target domain.Product) bool {
	for _, item := range list {
		if item == target {
			return true
		}
	}
	return false
}

func containsOrderType(list []domain.OrderType, target domain.OrderType) bool {
	for _, item := range list {
		if item == target {
			return true
		}
	}
	return false
}
