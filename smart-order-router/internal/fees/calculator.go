package fees

import (
	"fmt"
	"time"

	"trading-india/smart-order-router/internal/domain"
)

// FindEffectiveSchedule resolves a versioned fee schedule matching (broker, venue, segment, product)
// effective on the UTC calendar date of evalTime.
func FindEffectiveSchedule(
	schedules []domain.FeeSchedule,
	broker string,
	venue domain.Venue,
	segment domain.Segment,
	product domain.Product,
	evalTime time.Time,
) (*domain.FeeSchedule, *domain.RouterError) {
	dateStr := evalTime.UTC().Format("2006-01-02")
	var matched *domain.FeeSchedule
	for i := range schedules {
		s := &schedules[i]
		if s.Broker != broker || s.Venue != venue || s.Segment != segment || s.Product != product {
			continue
		}
		if dateStr >= s.EffectiveFrom && (s.EffectiveTo == "" || dateStr <= s.EffectiveTo) {
			if matched == nil || s.Version > matched.Version {
				matched = s
			}
		}
	}
	if matched == nil {
		return nil, domain.NewError(
			domain.ErrMissingFeeSchedule,
			fmt.Sprintf("no effective fee schedule for broker=%s venue=%s segment=%s product=%s on %s",
				broker, venue, segment, product, dateStr),
		)
	}
	return matched, nil
}

// EstimateCharges computes exact integer paise charges for a single-leg order using a versioned FeeSchedule.
func EstimateCharges(
	sched domain.FeeSchedule,
	side domain.Side,
	pricePaise int64,
	qty int64,
) domain.FeeBreakdown {
	notional := pricePaise * qty

	// 1. Brokerage: flat + percentage capped by BrokerageCapPaise (if cap > 0)
	brokerage := sched.BrokerageFlatPaise
	if sched.BrokerageBps > 0 {
		pct := domain.MulDivRound(notional, sched.BrokerageBps, 10000)
		if sched.BrokerageCapPaise > 0 && pct > sched.BrokerageCapPaise {
			pct = sched.BrokerageCapPaise
		}
		brokerage += pct
	}

	// 2. STT (Securities Transaction Tax)
	var stt int64
	if side == domain.SideBuy && sched.STTBpsBuy > 0 {
		stt = domain.MulDivRound(notional, sched.STTBpsBuy, 10000)
	} else if side == domain.SideSell && sched.STTBpsSell > 0 {
		denom := int64(10000)
		if sched.STTBpsSellScale10 {
			denom = 100000 // e.g., 25 / 100000 = 0.025% for intraday equity sell
		}
		stt = domain.MulDivRound(notional, sched.STTBpsSell, denom)
	}

	// 3. Exchange transaction charges (parts per 10,000,000, i.e., 297 = 0.00297%)
	exchangeTxn := domain.MulDivRound(notional, sched.ExchangeTxnPer100k, 10000000)

	// 4. SEBI turnover charges (e.g., 1000 paise = Rs 10 per Rs 1 Crore = 1,000,000,000 paise)
	sebi := domain.MulDivRound(notional, sched.SEBIPerCrorePaise, 1000000000)

	// 5. Stamp duty (buy side only in India)
	var stamp int64
	if side == domain.SideBuy && sched.StampDutyBpsBuy > 0 {
		denom := int64(10000)
		if sched.StampDutyBpsBuyScale10 {
			denom = 100000 // e.g., 15 / 100000 = 0.015% CNC buy; 3 / 100000 = 0.003% MIS/F&O buy
		}
		stamp = domain.MulDivRound(notional, sched.StampDutyBpsBuy, denom)
	}

	// 6. GST on (Brokerage + Exchange Txn + SEBI charges)
	taxable := brokerage + exchangeTxn + sebi
	gst := domain.MulDivRound(taxable, sched.GSTBps, 10000)

	// 7. DP charges (CNC equity sell only)
	var dp int64
	if side == domain.SideSell && sched.DPChargeSellPaise > 0 {
		dp = sched.DPChargeSellPaise
	}

	total := brokerage + stt + exchangeTxn + sebi + stamp + gst + dp

	return domain.FeeBreakdown{
		ScheduleID:        sched.ScheduleID,
		ScheduleVersion:   sched.Version,
		NotionalPaise:     notional,
		BrokeragePaise:    brokerage,
		STTPaise:          stt,
		ExchangeTxnPaise:  exchangeTxn,
		SEBIChargesPaise:  sebi,
		StampDutyPaise:    stamp,
		GSTPaise:          gst,
		DPChargePaise:     dp,
		TotalChargesPaise: total,
		TotalChargesINR:   domain.FormatINR(total),
	}
}
