// Package money implements the platform's exact INR arithmetic.
//
// No value in this package is ever a float. Cash-equity prices, notionals and
// ledger amounts are integer paise. Fee components that need finer precision
// use Micro (10^-4 INR, the scale the settlement engine uses) and are rounded
// to paise only at a named boundary via an explicit Rounding.
package money

import (
	"errors"
	"fmt"
	"math"
	"strings"
)

// Paise is an exact INR amount in 1/100 rupee.
type Paise int64

// Micro is an exact INR amount in 1/10000 rupee (sub-paise fixed point).
type Micro int64

// MicroPerPaise is the number of Micro units in one paisa.
const MicroPerPaise = 100

var (
	// ErrOverflow is returned when an operation would exceed int64.
	ErrOverflow = errors.New("money: arithmetic overflow")
	// ErrSyntax is returned for malformed decimal strings.
	ErrSyntax = errors.New("money: invalid decimal amount")
	// ErrPrecision is returned when a decimal carries more digits than the target scale.
	ErrPrecision = errors.New("money: amount has more precision than the target scale")
)

// Rounding names a rounding rule. Rounding only ever happens at a named boundary.
type Rounding string

const (
	RoundHalfUp   Rounding = "half_up"   // ties away from zero
	RoundHalfEven Rounding = "half_even" // banker's rounding
	RoundDown     Rounding = "down"      // toward zero
	RoundUp       Rounding = "up"        // away from zero
)

// Add returns a+b or ErrOverflow.
func Add(a, b Paise) (Paise, error) {
	s := a + b
	if (b > 0 && s < a) || (b < 0 && s > a) {
		return 0, ErrOverflow
	}
	return s, nil
}

// Sub returns a-b or ErrOverflow.
func Sub(a, b Paise) (Paise, error) {
	d := a - b
	if (b > 0 && d > a) || (b < 0 && d < a) {
		return 0, ErrOverflow
	}
	return d, nil
}

// MulQty returns price*qty or ErrOverflow. qty must be non-negative.
func MulQty(price Paise, qty int64) (Paise, error) {
	if qty < 0 {
		return 0, fmt.Errorf("money: negative quantity %d", qty)
	}
	if price == 0 || qty == 0 {
		return 0, nil
	}
	p := int64(price)
	if p == math.MinInt64 {
		return 0, ErrOverflow
	}
	abs := p
	if abs < 0 {
		abs = -abs
	}
	if abs > math.MaxInt64/qty {
		return 0, ErrOverflow
	}
	return Paise(p * qty), nil
}

// Sum adds all values or returns ErrOverflow.
func Sum(vs ...Paise) (Paise, error) {
	var t Paise
	var err error
	for _, v := range vs {
		if t, err = Add(t, v); err != nil {
			return 0, err
		}
	}
	return t, nil
}

// ToMicro converts paise to Micro exactly.
func (p Paise) ToMicro() (Micro, error) {
	v := int64(p)
	if v > math.MaxInt64/MicroPerPaise || v < math.MinInt64/MicroPerPaise {
		return 0, ErrOverflow
	}
	return Micro(v * MicroPerPaise), nil
}

// ToPaise rounds a Micro amount to paise under the named rule.
func (m Micro) ToPaise(r Rounding) (Paise, error) {
	q, err := divRound(int64(m), MicroPerPaise, r)
	return Paise(q), err
}

// RateOf returns amount * ratePPM/1e6 expressed in Micro, rounding the Micro
// result under r. ratePPM is a rate in parts per million of the amount
// (0.1% = 1000).
func RateOf(amount Paise, ratePPM int64, r Rounding) (Micro, error) {
	if ratePPM < 0 {
		return 0, fmt.Errorf("money: negative rate %d", ratePPM)
	}
	a := int64(amount)
	if a < 0 {
		return 0, fmt.Errorf("money: negative base amount %d", a)
	}
	// micro = paise*100 * ppm / 1e6 = paise*ppm / 1e4
	if ratePPM != 0 && a > math.MaxInt64/ratePPM {
		return 0, ErrOverflow
	}
	q, err := divRound(a*ratePPM, 10000, r)
	return Micro(q), err
}

func divRound(n, d int64, r Rounding) (int64, error) {
	if d <= 0 {
		return 0, fmt.Errorf("money: non-positive divisor %d", d)
	}
	q, rem := n/d, n%d
	if rem == 0 {
		return q, nil
	}
	neg := n < 0
	if rem < 0 {
		rem = -rem
	}
	away := func() int64 {
		if neg {
			return q - 1
		}
		return q + 1
	}
	switch r {
	case RoundDown:
		return q, nil
	case RoundUp:
		return away(), nil
	case RoundHalfUp:
		if rem*2 >= d {
			return away(), nil
		}
		return q, nil
	case RoundHalfEven:
		switch {
		case rem*2 > d:
			return away(), nil
		case rem*2 < d:
			return q, nil
		case q%2 != 0:
			return away(), nil
		default:
			return q, nil
		}
	default:
		return 0, fmt.Errorf("money: unknown rounding rule %q", r)
	}
}

// ParsePaise parses an exact decimal rupee string ("100", "100.5", "100.05")
// into paise. More than two fractional digits is ErrPrecision, never rounded.
func ParsePaise(s string) (Paise, error) {
	v, err := parseScaled(s, 2)
	return Paise(v), err
}

// ParseMicro parses an exact decimal rupee string with up to four fractional digits.
func ParseMicro(s string) (Micro, error) {
	v, err := parseScaled(s, 4)
	return Micro(v), err
}

func parseScaled(s string, scale int) (int64, error) {
	if s == "" {
		return 0, ErrSyntax
	}
	neg := false
	body := s
	if body[0] == '-' {
		neg, body = true, body[1:]
	}
	intPart, frac, hasDot := strings.Cut(body, ".")
	if intPart == "" || (hasDot && frac == "") {
		return 0, fmt.Errorf("%w: %q", ErrSyntax, s)
	}
	if len(intPart) > 1 && intPart[0] == '0' {
		return 0, fmt.Errorf("%w: leading zero in %q", ErrSyntax, s)
	}
	if len(frac) > scale {
		return 0, fmt.Errorf("%w: %q (scale %d)", ErrPrecision, s, scale)
	}
	digits := intPart + frac + strings.Repeat("0", scale-len(frac))
	var v int64
	for _, c := range digits {
		if c < '0' || c > '9' {
			return 0, fmt.Errorf("%w: %q", ErrSyntax, s)
		}
		d := int64(c - '0')
		if v > (math.MaxInt64-d)/10 {
			return 0, ErrOverflow
		}
		v = v*10 + d
	}
	if neg {
		if v == 0 {
			return 0, fmt.Errorf("%w: negative zero %q", ErrSyntax, s)
		}
		v = -v
	}
	return v, nil
}

// String renders paise as an exact decimal rupee string with two fractional digits.
func (p Paise) String() string { return formatScaled(int64(p), 2) }

// String renders Micro as an exact decimal rupee string with four fractional digits.
func (m Micro) String() string { return formatScaled(int64(m), 4) }

func formatScaled(v int64, scale int) string {
	neg := v < 0
	// Work in uint64 so MinInt64 is representable.
	u := uint64(v)
	if neg {
		u = uint64(-(v + 1)) + 1
	}
	pow := uint64(1)
	for i := 0; i < scale; i++ {
		pow *= 10
	}
	s := fmt.Sprintf("%d.%0*d", u/pow, scale, u%pow)
	if neg {
		return "-" + s
	}
	return s
}

// OnTick reports whether price is a positive multiple of tick.
func OnTick(price, tick Paise) bool {
	return tick > 0 && price > 0 && price%tick == 0
}

// MidHalfPaise returns bid+ask, i.e. the exact midpoint expressed in half-paise,
// so half-paise midpoints are never rounded or converted to floating point.
func MidHalfPaise(bid, ask Paise) (int64, error) {
	s, err := Add(bid, ask)
	return int64(s), err
}
