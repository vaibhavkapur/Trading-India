package contract

import (
	"bytes"
	"encoding/json"
	"math"
	"math/big"
	"strconv"
	"strings"
)

// MulCheck multiplies two non-negative int64 values and reports overflow.
func MulCheck(a, b int64) (int64, bool) {
	if a < 0 || b < 0 {
		return 0, false
	}
	if a == 0 || b == 0 {
		return 0, true
	}
	if a > math.MaxInt64/b {
		return 0, false
	}
	return a * b, true
}

// AddCheck adds two int64 values and reports overflow.
func AddCheck(a, b int64) (int64, bool) {
	if (b > 0 && a > math.MaxInt64-b) || (b < 0 && a < math.MinInt64-b) {
		return 0, false
	}
	return a + b, true
}

// MulDivHalfUp returns round_half_up(a*b/d) for non-negative operands using
// arbitrary precision, so no intermediate product can overflow.
func MulDivHalfUp(a, b, d int64) (int64, bool) {
	if a < 0 || b < 0 || d <= 0 {
		return 0, false
	}
	num := new(big.Int).Mul(big.NewInt(a), big.NewInt(b))
	num.Mul(num, big.NewInt(2))
	num.Add(num, big.NewInt(d))
	num.Quo(num, big.NewInt(2*d))
	if !num.IsInt64() {
		return 0, false
	}
	return num.Int64(), true
}

// FormatINR renders paise as rupees with Indian digit grouping, for example
// 2450500 -> "₹24,505.00" and 1234567890 -> "₹1,23,45,678.90".
func FormatINR(paise int64) string {
	neg := paise < 0
	// The magnitude is taken as unsigned so that the most negative int64,
	// which has no positive counterpart, formats correctly.
	abs := uint64(paise)
	if neg {
		abs = uint64(-(paise + 1)) + 1
	}
	rupees := strconv.FormatUint(abs/100, 10)
	frac := int64(abs % 100)

	var groups []string
	if len(rupees) > 3 {
		groups = append(groups, rupees[len(rupees)-3:])
		rupees = rupees[:len(rupees)-3]
		for len(rupees) > 2 {
			groups = append([]string{rupees[len(rupees)-2:]}, groups...)
			rupees = rupees[:len(rupees)-2]
		}
	}
	groups = append([]string{rupees}, groups...)

	out := "₹" + strings.Join(groups, ",") + "." + pad2(frac)
	if neg {
		return "-" + out
	}
	return out
}

func pad2(v int64) string {
	if v < 10 {
		return "0" + strconv.FormatInt(v, 10)
	}
	return strconv.FormatInt(v, 10)
}

// MarshalJSON encodes v without HTML escaping. Evidence is hashed as raw
// bytes, so re-encoding it must never rewrite '<', '>' or '&'.
func MarshalJSON(v any) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return nil, err
	}
	return bytes.TrimRight(buf.Bytes(), "\n"), nil
}
