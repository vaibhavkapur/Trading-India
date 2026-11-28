package domain

import (
	"fmt"
	"math/big"
)

// FormatINR converts exact integer paise (1 INR = 100 paise) into an exact decimal string.
func FormatINR(paise int64) string {
	neg := paise < 0
	abs := paise
	if neg {
		abs = -abs
	}
	rupees := abs / 100
	rem := abs % 100
	if neg {
		return fmt.Sprintf("-₹%d.%02d", rupees, rem)
	}
	return fmt.Sprintf("₹%d.%02d", rupees, rem)
}

// MulDivRound computes round(a * b / denom) using arbitrary-precision big.Int
// to guarantee exact fixed-point integer arithmetic without overflow or float drift.
func MulDivRound(a, b, denom int64) int64 {
	if denom <= 0 || a == 0 || b == 0 {
		return 0
	}
	num := new(big.Int).Mul(big.NewInt(a), big.NewInt(b))
	d := big.NewInt(denom)
	half := new(big.Int).Div(d, big.NewInt(2))
	if num.Sign() >= 0 {
		num.Add(num, half)
	} else {
		num.Sub(num, half)
	}
	q := new(big.Int).Quo(num, d)
	return q.Int64()
}

// Int64Ptr returns a pointer to v (helper for nullable fixture/test fields).
func Int64Ptr(v int64) *int64 {
	return &v
}
