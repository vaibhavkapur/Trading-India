package domain

import (
	"fmt"
	"math"
)

// Int64Ptr allocates an int64 pointer for nullable monetary/quantity fields.
func Int64Ptr(v int64) *int64 {
	x := v
	return &x
}

// SafeMul multiplies two non-negative int64 values with overflow detection.
func SafeMul(a, b int64) (int64, error) {
	if a == 0 || b == 0 {
		return 0, nil
	}
	if a < 0 || b < 0 {
		// Allow signed PnL multiplication carefully.
		res := a * b
		if res/a != b {
			return 0, fmt.Errorf("int64 overflow multiplying %d and %d", a, b)
		}
		return res, nil
	}
	if a > math.MaxInt64/b {
		return 0, fmt.Errorf("int64 overflow multiplying %d and %d", a, b)
	}
	return a * b, nil
}

// MulDivRound computes floor((amount * num + den/2) / den) using exact integer arithmetic (half-up).
func MulDivRound(amount, num, den int64) int64 {
	if amount == 0 || num == 0 || den <= 0 {
		return 0
	}
	// Use 128-bit style split to avoid overflow on large notional values.
	q := amount / den
	r := amount % den
	return q*num + (r*num+den/2)/den
}

// CalculateCharges computes synthetic Indian cash equity charges in exact paise.
// Rates expressed in bps use denominator 10_000; bps_hundredths use denominator 1_000_000.
func CalculateCharges(grossPaise int64, exchange, side, product string, sched FeeSchedule) ChargeBreakdown {
	var brokerage int64
	if product == "CNC" {
		brokerage = sched.CNCBrokeragePaise
	} else {
		brokerage = MulDivRound(grossPaise, sched.MISBrokerageBps, 10000)
		if sched.MISBrokerageCapPaise > 0 && brokerage > sched.MISBrokerageCapPaise {
			brokerage = sched.MISBrokerageCapPaise
		}
	}

	var stt int64
	if product == "CNC" {
		stt = MulDivRound(grossPaise, sched.STTCNCBps, 10000)
	} else if side == "SELL" {
		stt = MulDivRound(grossPaise, sched.STTMISSellBpsHundredths, 1000000)
	}

	var exchTxn int64
	if exchange == "BSE" {
		exchTxn = MulDivRound(grossPaise, sched.BSETxnBpsHundredths, 1000000)
	} else {
		exchTxn = MulDivRound(grossPaise, sched.NSETxnBpsHundredths, 1000000)
	}

	sebi := MulDivRound(grossPaise, sched.SEBIBpsHundredths, 1000000)

	var stamp int64
	if side == "BUY" {
		if product == "CNC" {
			stamp = MulDivRound(grossPaise, sched.StampCNCBuyBpsHundredths, 1000000)
		} else {
			stamp = MulDivRound(grossPaise, sched.StampMISBuyBpsHundredths, 1000000)
		}
	}

	gstBase := brokerage + exchTxn + sebi
	gst := MulDivRound(gstBase, sched.GSTPercent, 100)

	total := brokerage + stt + exchTxn + sebi + stamp + gst
	return ChargeBreakdown{
		FeeScheduleVersion: sched.FeeScheduleVersion,
		BrokeragePaise:     brokerage,
		STTPaise:           stt,
		ExchangeTxnPaise:   exchTxn,
		SEBIChargesPaise:   sebi,
		StampDutyPaise:     stamp,
		GSTPaise:           gst,
		TotalChargesPaise:  total,
	}
}

// CalculateMarginRequiredPaise computes estimated required margin in exact paise.
func CalculateMarginRequiredPaise(grossPaise int64, side, product string, sched FeeSchedule) int64 {
	if product == "CNC" {
		if side == "SELL" {
			// Delivery sell relies on settled holdings rather than cash margin.
			return 0
		}
		return MulDivRound(grossPaise, sched.CNCMarginPercent, 100)
	}
	return MulDivRound(grossPaise, sched.MISMarginPercent, 100)
}
