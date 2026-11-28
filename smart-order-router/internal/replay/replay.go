package replay

import (
	"context"
	"fmt"
	"sort"

	"trading-india/smart-order-router/internal/domain"
	"trading-india/smart-order-router/internal/router"
)

// BaselineSummary summarizes replay metrics for one routing strategy across a common synthetic corpus.
type BaselineSummary struct {
	Strategy            string         `json:"strategy"`
	Description         string         `json:"description"`
	TotalOrders         int            `json:"total_orders"`
	RoutedOrders        int            `json:"routed_orders"`
	NoRouteOrders       int            `json:"no_route_orders"`
	TotalFeesPaise      int64          `json:"total_fees_paise"`
	TotalFeesINR        string         `json:"total_fees_inr"`
	AvgSpreadBps        int64          `json:"avg_spread_bps"`
	AvgP95LatencyMs     int64          `json:"avg_p95_latency_ms"`
	AvgHealthSuccessBps int64          `json:"avg_health_success_bps"`
	BrokerSelections    map[string]int `json:"broker_selections"`
}

// OrderComparison compares smart router vs baselines for an individual corpus order.
type OrderComparison struct {
	RequestID       string                `json:"request_id"`
	Symbol          string                `json:"symbol"`
	Segment         domain.Segment        `json:"segment"`
	Side            domain.Side           `json:"side"`
	Quantity        int64                 `json:"quantity"`
	Product         domain.Product        `json:"product"`
	SmartStatus     domain.DecisionStatus `json:"smart_status"`
	SmartBroker     string                `json:"smart_broker,omitempty"`
	SmartVenue      domain.Venue          `json:"smart_venue,omitempty"`
	SmartFeesPaise  int64                 `json:"smart_fees_paise"`
	SmartScore      int64                 `json:"smart_score"`
	BaselineChoices map[string]string     `json:"baseline_choices"`
}

// CorpusReport holds deterministic M4 replay results across all strategies.
type CorpusReport struct {
	SchemaVersion string            `json:"schema_version"`
	Seed          int64             `json:"seed"`
	TotalOrders   int               `json:"total_orders"`
	Baselines     []BaselineSummary `json:"baselines"`
	Orders        []OrderComparison `json:"orders"`
	Notes         []string          `json:"notes"`
}

type strategyDef struct {
	name        string
	description string
	brokerOnly  string
	weights     *domain.ScoreWeights
}

// RunCorpusReplay replays the same synthetic order corpus against the smart router and 4 baselines.
func RunCorpusReplay(
	ctx context.Context,
	eng *router.Engine,
	seed int64,
	orders []domain.RouteRequest,
	snap domain.RoutingSnapshot,
) CorpusReport {
	costOnly := domain.ScoreWeights{CostBps: 10000}
	latencyOnly := domain.ScoreWeights{LatencyBps: 10000}

	strategies := []strategyDef{
		{
			name:        "smart_router_balanced",
			description: "Constrained multi-factor router (cost 35%, spread 20%, health 20%, latency 15%, margin 10%)",
		},
		{
			name:        "baseline_fixed_zerodha",
			description: "Fixed single-broker baseline pinned to Zerodha",
			brokerOnly:  "zerodha",
		},
		{
			name:        "baseline_fixed_upstox",
			description: "Fixed single-broker baseline pinned to Upstox",
			brokerOnly:  "upstox",
		},
		{
			name:        "baseline_lowest_cost_only",
			description: "Single-factor baseline optimizing estimated all-in cost only (100% cost weight)",
			weights:     &costOnly,
		},
		{
			name:        "baseline_lowest_latency_only",
			description: "Single-factor baseline optimizing broker p95 latency only (100% latency weight)",
			weights:     &latencyOnly,
		},
	}

	summaries := make([]BaselineSummary, len(strategies))
	comparisons := make([]OrderComparison, len(orders))
	for i, ord := range orders {
		comparisons[i] = OrderComparison{
			RequestID:       ord.RequestID,
			Symbol:          ord.Instrument.Symbol,
			Segment:         ord.Instrument.Segment,
			Side:            ord.Side,
			Quantity:        ord.Quantity,
			Product:         ord.Product,
			BaselineChoices: make(map[string]string),
		}
	}

	for sIdx, strat := range strategies {
		sum := BaselineSummary{
			Strategy:         strat.name,
			Description:      strat.description,
			TotalOrders:      len(orders),
			BrokerSelections: make(map[string]int),
		}
		var spreadSum, latencySum, healthSum int64

		filteredSnap := filterSnapshotByBroker(snap, strat.brokerOnly)
		for oIdx, ord := range orders {
			reqCopy := ord
			if strat.weights != nil {
				w := *strat.weights
				reqCopy.Weights = &w
			}
			dec := eng.Route(ctx, reqCopy, filteredSnap)

			if dec.Status == domain.StatusRouted && dec.SelectedRoute != nil {
				sel := dec.SelectedRoute
				sum.RoutedOrders++
				sum.TotalFeesPaise += sel.Score.EstimatedFeesPaise
				spreadSum += sel.Score.SpreadBps
				latencySum += sel.Score.P95LatencyMs
				healthSum += sel.Score.HealthSuccessBps
				sum.BrokerSelections[sel.Broker]++

				choiceLabel := fmt.Sprintf("%s/%s (%s)", sel.Broker, sel.Venue, sel.Score.FeeBreakdown.TotalChargesINR)
				comparisons[oIdx].BaselineChoices[strat.name] = choiceLabel
				if strat.name == "smart_router_balanced" {
					comparisons[oIdx].SmartStatus = dec.Status
					comparisons[oIdx].SmartBroker = sel.Broker
					comparisons[oIdx].SmartVenue = sel.Venue
					comparisons[oIdx].SmartFeesPaise = sel.Score.EstimatedFeesPaise
					comparisons[oIdx].SmartScore = sel.Score.TotalScore
				}
			} else {
				sum.NoRouteOrders++
				comparisons[oIdx].BaselineChoices[strat.name] = fmt.Sprintf("NO_ROUTE (%s)", dec.ErrorCode)
				if strat.name == "smart_router_balanced" {
					comparisons[oIdx].SmartStatus = dec.Status
				}
			}
		}

		if sum.RoutedOrders > 0 {
			n := int64(sum.RoutedOrders)
			sum.AvgSpreadBps = domain.MulDivRound(spreadSum, 1, n)
			sum.AvgP95LatencyMs = domain.MulDivRound(latencySum, 1, n)
			sum.AvgHealthSuccessBps = domain.MulDivRound(healthSum, 1, n)
		}
		sum.TotalFeesINR = domain.FormatINR(sum.TotalFeesPaise)
		summaries[sIdx] = sum
	}

	sort.SliceStable(comparisons, func(i, j int) bool {
		return comparisons[i].RequestID < comparisons[j].RequestID
	})

	return CorpusReport{
		SchemaVersion: domain.CorpusSchemaVersionV1,
		Seed:          seed,
		TotalOrders:   len(orders),
		Baselines:     summaries,
		Orders:        comparisons,
		Notes: []string{
			"All inputs are synthetic Indian-market fixtures; replay metrics are for deterministic routing verification only.",
			"Fixed-broker baselines fail closed on orders where that broker lacks sufficient margin, capability, or fresh quotes.",
			domain.ExecutionDisclaimer,
		},
	}
}

func filterSnapshotByBroker(snap domain.RoutingSnapshot, broker string) domain.RoutingSnapshot {
	if broker == "" {
		return snap
	}
	out := domain.RoutingSnapshot{
		EntityRateLimit: snap.EntityRateLimit,
		Health:          snap.Health,
		Quotes:          snap.Quotes,
		FeeSchedules:    snap.FeeSchedules,
	}
	for _, a := range snap.Accounts {
		if a.Broker == broker {
			out.Accounts = append(out.Accounts, a)
		}
	}
	return out
}
