package charges

import (
	"strings"

	"trading-india/paper-trading-platform/internal/domain"
)

const rateScale int64 = 10_000_000 // parts per 10 million (1% = 100,000; 1 bps = 1,000; 0.00297% = 297)

// Schedule defines effective-dated Indian transaction cost parameters using exact integer rates.
// All rates are expressed in parts-per-10-million (Per10M) unless suffixed with Paise.
type Schedule struct {
	SchemaVersion string `json:"schema_version"`
	Version       string `json:"version"`
	EffectiveDate string `json:"effective_date"`

	// Equity Delivery (CNC)
	CNCBrokeragePer10M   int64        `json:"cnc_brokerage_per_10m"`
	CNCBrokerageCapPaise domain.Paise `json:"cnc_brokerage_cap_paise"`
	CNCSTTBuyPer10M      int64        `json:"cnc_stt_buy_per_10m"`   // 0.10% = 10000
	CNCSTTSellPer10M     int64        `json:"cnc_stt_sell_per_10m"`  // 0.10% = 10000
	CNCStampBuyPer10M    int64        `json:"cnc_stamp_buy_per_10m"` // 0.015% = 1500

	// Equity Intraday (MIS)
	MISBrokeragePer10M   int64        `json:"mis_brokerage_per_10m"`   // 0.03% = 3000
	MISBrokerageCapPaise domain.Paise `json:"mis_brokerage_cap_paise"` // ₹20 = 2000 paise
	MISSTTSellPer10M     int64        `json:"mis_stt_sell_per_10m"`    // 0.025% = 2500
	MISStampBuyPer10M    int64        `json:"mis_stamp_buy_per_10m"`   // 0.003% = 300

	// F&O segment illustrative rates
	FOFlatBrokeragePaise domain.Paise `json:"fo_flat_brokerage_paise"` // ₹20 = 2000 paise
	FOSTTSellPer10M      int64        `json:"fo_stt_sell_per_10m"`     // 0.02% = 2000
	FOStampBuyPer10M     int64        `json:"fo_stamp_buy_per_10m"`    // 0.002% = 200
	FOExchangeTxnPer10M  int64        `json:"fo_exchange_txn_per_10m"` // 0.00173% = 173

	// Exchange & Regulatory fees
	NSECashTxnPer10M int64 `json:"nse_cash_txn_per_10m"` // 0.00297% = 297
	BSECashTxnPer10M int64 `json:"bse_cash_txn_per_10m"` // 0.00375% = 375
	SEBIFeePer10M    int64 `json:"sebi_fee_per_10m"`     // ₹10/crore = 0.0001% = 10
	GSTRatePct       int64 `json:"gst_rate_pct"`         // 18%
}

// DefaultSchedule returns an illustrative effective-dated Indian discount-broker fee schedule.
// Exact broker/exchange circulars must be verified before any production cost modeling (see docs/assumptions.md).
func DefaultSchedule() Schedule {
	return Schedule{
		SchemaVersion:        domain.SchemaChargeSchedule,
		Version:              "in-charges/2026-11-v1",
		EffectiveDate:        "2026-11-01",
		CNCBrokeragePer10M:   0,
		CNCBrokerageCapPaise: 0,
		CNCSTTBuyPer10M:      10_000, // 0.10%
		CNCSTTSellPer10M:     10_000, // 0.10%
		CNCStampBuyPer10M:    1_500,  // 0.015%
		MISBrokeragePer10M:   3_000,  // 0.03%
		MISBrokerageCapPaise: 2_000,  // ₹20.00
		MISSTTSellPer10M:     2_500,  // 0.025%
		MISStampBuyPer10M:    300,    // 0.003%
		FOFlatBrokeragePaise: 2_000,  // ₹20.00
		FOSTTSellPer10M:      2_000,  // 0.02%
		FOStampBuyPer10M:     200,    // 0.002%
		FOExchangeTxnPer10M:  173,    // 0.00173%
		NSECashTxnPer10M:     297,    // 0.00297%
		BSECashTxnPer10M:     375,    // 0.00375%
		SEBIFeePer10M:        10,     // 0.0001%
		GSTRatePct:           18,
	}
}

// Calculate computes itemized Indian transaction charges in exact integer paise.
func (s Schedule) Calculate(exchange, segment string, product domain.ProductType, side domain.Side, grossValuePaise domain.Paise) domain.ChargeBreakdown {
	out := domain.ChargeBreakdown{ScheduleVersion: s.Version}
	if grossValuePaise <= 0 {
		return out
	}

	exch := strings.ToUpper(strings.TrimSpace(exchange))
	seg := strings.ToUpper(strings.TrimSpace(segment))

	if seg == "FO" {
		out.BrokeragePaise = s.FOFlatBrokeragePaise
		if side == domain.SideSell {
			out.STTPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.FOSTTSellPer10M, rateScale)
		} else {
			out.StampDutyPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.FOStampBuyPer10M, rateScale)
		}
		out.ExchangeTxnPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.FOExchangeTxnPer10M, rateScale)
	} else {
		// Cash equity (NSE/BSE)
		if product == domain.ProductMIS {
			b := domain.MulDivRoundHalfUp(grossValuePaise, s.MISBrokeragePer10M, rateScale)
			if s.MISBrokerageCapPaise > 0 && b > s.MISBrokerageCapPaise {
				b = s.MISBrokerageCapPaise
			}
			out.BrokeragePaise = b
			if side == domain.SideSell {
				out.STTPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.MISSTTSellPer10M, rateScale)
			} else {
				out.StampDutyPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.MISStampBuyPer10M, rateScale)
			}
		} else {
			b := domain.MulDivRoundHalfUp(grossValuePaise, s.CNCBrokeragePer10M, rateScale)
			if s.CNCBrokerageCapPaise > 0 && b > s.CNCBrokerageCapPaise {
				b = s.CNCBrokerageCapPaise
			}
			out.BrokeragePaise = b
			if side == domain.SideBuy {
				out.STTPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.CNCSTTBuyPer10M, rateScale)
				out.StampDutyPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.CNCStampBuyPer10M, rateScale)
			} else {
				out.STTPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.CNCSTTSellPer10M, rateScale)
			}
		}
		if exch == "BSE" {
			out.ExchangeTxnPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.BSECashTxnPer10M, rateScale)
		} else {
			out.ExchangeTxnPaise = domain.MulDivRoundHalfUp(grossValuePaise, s.NSECashTxnPer10M, rateScale)
		}
	}

	out.SEBIFeePaise = domain.MulDivRoundHalfUp(grossValuePaise, s.SEBIFeePer10M, rateScale)
	gstBase := out.BrokeragePaise + out.ExchangeTxnPaise + out.SEBIFeePaise
	out.GSTPaise = domain.MulDivRoundHalfUp(gstBase, s.GSTRatePct, 100)
	out.TotalPaise = out.BrokeragePaise + out.STTPaise + out.ExchangeTxnPaise + out.SEBIFeePaise + out.StampDutyPaise + out.GSTPaise
	return out
}

// EstimateBuyReserveCharges estimates worst-case buy-side charges (including small rounding headroom for partial fills).
func (s Schedule) EstimateBuyReserveCharges(exchange, segment string, product domain.ProductType, maxGrossPaise domain.Paise) domain.Paise {
	base := s.Calculate(exchange, segment, product, domain.SideBuy, maxGrossPaise).TotalPaise
	// Add 200 paise (₹2) rounding headroom across multiple partial fills.
	return base + 200
}
