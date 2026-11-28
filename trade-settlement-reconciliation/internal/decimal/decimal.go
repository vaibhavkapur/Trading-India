package decimal

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"strings"
)

// Scale is the fixed-point precision: 4 decimal places (0.0001 INR = 1/100 paisa).
const (
	Scale       = 4
	ScaleFactor = int64(10000)
)

// Decimal represents an exact fixed-point monetary or price quantity scaled by 10^4.
// Arithmetic never uses floating-point representation.
type Decimal struct {
	scaled int64
}

// Zero returns the exact zero Decimal.
func Zero() Decimal { return Decimal{scaled: 0} }

// FromScaled constructs a Decimal directly from scaled int64 units (10^-4).
func FromScaled(v int64) Decimal { return Decimal{scaled: v} }

// FromInt constructs a Decimal from a whole integer.
func FromInt(v int64) (Decimal, error) {
	if v > math.MaxInt64/ScaleFactor || v < math.MinInt64/ScaleFactor {
		return Decimal{}, fmt.Errorf("decimal overflow for integer %d", v)
	}
	return Decimal{scaled: v * ScaleFactor}, nil
}

// MustParse parses a decimal string or panics (intended for constants/tests).
func MustParse(s string) Decimal {
	d, err := Parse(s)
	if err != nil {
		panic(err)
	}
	return d
}

// Parse converts a base-10 decimal string (e.g. "2845.50", "-12.0350", "1,250.25")
// into an exact Decimal with up to 4 fractional digits. Rejects scientific notation,
// NaN/Inf, excess precision beyond 4 fractional digits, and invalid characters.
func Parse(raw string) (Decimal, error) {
	s := strings.TrimSpace(raw)
	if s == "" {
		return Decimal{}, fmt.Errorf("empty decimal string")
	}
	// Strip Indian/standard thousands separators if present.
	s = strings.ReplaceAll(s, ",", "")

	neg := false
	switch s[0] {
	case '-':
		neg = true
		s = s[1:]
	case '+':
		s = s[1:]
	}
	if s == "" {
		return Decimal{}, fmt.Errorf("invalid decimal %q", raw)
	}

	parts := strings.Split(s, ".")
	if len(parts) > 2 {
		return Decimal{}, fmt.Errorf("invalid decimal %q: multiple decimal points", raw)
	}
	intPart := parts[0]
	fracPart := ""
	if len(parts) == 2 {
		fracPart = parts[1]
	}
	if intPart == "" && fracPart == "" {
		return Decimal{}, fmt.Errorf("invalid decimal %q", raw)
	}
	if len(fracPart) > Scale {
		// Allow trailing zeros beyond scale if they are strictly '0'.
		trimmed := strings.TrimRight(fracPart, "0")
		if len(trimmed) > Scale {
			return Decimal{}, fmt.Errorf("decimal %q exceeds max precision of %d decimal places", raw, Scale)
		}
		fracPart = trimmed
	}

	var intVal int64
	for i := 0; i < len(intPart); i++ {
		c := intPart[i]
		if c < '0' || c > '9' {
			return Decimal{}, fmt.Errorf("invalid digit %q in decimal %q", c, raw)
		}
		digit := int64(c - '0')
		if intVal > (math.MaxInt64-digit)/10 {
			return Decimal{}, fmt.Errorf("decimal overflow in %q", raw)
		}
		intVal = intVal*10 + digit
	}

	var fracVal int64
	for i := 0; i < Scale; i++ {
		fracVal *= 10
		if i < len(fracPart) {
			c := fracPart[i]
			if c < '0' || c > '9' {
				return Decimal{}, fmt.Errorf("invalid fractional digit %q in decimal %q", c, raw)
			}
			fracVal += int64(c - '0')
		}
	}

	if intVal > (math.MaxInt64-fracVal)/ScaleFactor {
		return Decimal{}, fmt.Errorf("decimal overflow in %q", raw)
	}
	total := intVal*ScaleFactor + fracVal
	if neg {
		total = -total
	}
	return Decimal{scaled: total}, nil
}

// Scaled returns the underlying scaled int64 (units of 10^-4).
func (d Decimal) Scaled() int64 { return d.scaled }

// IsZero reports whether d == 0.
func (d Decimal) IsZero() bool { return d.scaled == 0 }

// Sign returns -1, 0, or +1.
func (d Decimal) Sign() int {
	if d.scaled < 0 {
		return -1
	}
	if d.scaled > 0 {
		return 1
	}
	return 0
}

// Neg returns -d.
func (d Decimal) Neg() Decimal { return Decimal{scaled: -d.scaled} }

// Abs returns |d|.
func (d Decimal) Abs() Decimal {
	if d.scaled < 0 {
		return Decimal{scaled: -d.scaled}
	}
	return d
}

// Add returns d + other.
func (d Decimal) Add(other Decimal) Decimal {
	return Decimal{scaled: d.scaled + other.scaled}
}

// Sub returns d - other.
func (d Decimal) Sub(other Decimal) Decimal {
	return Decimal{scaled: d.scaled - other.scaled}
}

// MulInt returns d * n (exact for quantity * price).
func (d Decimal) MulInt(n int64) (Decimal, error) {
	if n == 0 || d.scaled == 0 {
		return Zero(), nil
	}
	// Overflow check via division.
	res := d.scaled * n
	if res/n != d.scaled {
		return Decimal{}, fmt.Errorf("decimal multiplication overflow: %s * %d", d.String(), n)
	}
	return Decimal{scaled: res}, nil
}

// Cmp compares d and other: -1 if d < other, 0 if d == other, +1 if d > other.
func (d Decimal) Cmp(other Decimal) int {
	if d.scaled < other.scaled {
		return -1
	}
	if d.scaled > other.scaled {
		return 1
	}
	return 0
}

// Equal reports exact equality.
func (d Decimal) Equal(other Decimal) bool { return d.scaled == other.scaled }

// String formats the decimal with fixed 4 decimal places (e.g. "1250.5000").
func (d Decimal) String() string {
	v := d.scaled
	neg := v < 0
	if neg {
		v = -v
	}
	whole := v / ScaleFactor
	frac := v % ScaleFactor
	if neg {
		return fmt.Sprintf("-%d.%04d", whole, frac)
	}
	return fmt.Sprintf("%d.%04d", whole, frac)
}

// String2 formats the decimal with 2 decimal places when exact to paise, else 4.
func (d Decimal) String2() string {
	if d.scaled%100 == 0 {
		v := d.scaled
		neg := v < 0
		if neg {
			v = -v
		}
		whole := v / ScaleFactor
		paise := (v % ScaleFactor) / 100
		if neg {
			return fmt.Sprintf("-%d.%02d", whole, paise)
		}
		return fmt.Sprintf("%d.%02d", whole, paise)
	}
	return d.String()
}

// MarshalJSON encodes Decimal as a JSON string to preserve exact precision.
func (d Decimal) MarshalJSON() ([]byte, error) {
	return json.Marshal(d.String())
}

// UnmarshalJSON decodes a Decimal from a JSON string (or rejects null/invalid).
func (d *Decimal) UnmarshalJSON(data []byte) error {
	trimmed := bytes.TrimSpace(data)
	if bytes.Equal(trimmed, []byte("null")) {
		return fmt.Errorf("cannot unmarshal null into non-optional Decimal")
	}
	var s string
	if err := json.Unmarshal(trimmed, &s); err != nil {
		return fmt.Errorf("decimal must be encoded as a JSON string: %w", err)
	}
	parsed, err := Parse(s)
	if err != nil {
		return err
	}
	*d = parsed
	return nil
}

// OptionalDecimal preserves explicit missing/unknown values rather than coercing to zero.
type OptionalDecimal struct {
	Set   bool
	Value Decimal
}

// None returns an unset (unknown/missing) OptionalDecimal.
func None() OptionalDecimal { return OptionalDecimal{Set: false} }

// Some wraps a known Decimal value.
func Some(v Decimal) OptionalDecimal { return OptionalDecimal{Set: true, Value: v} }

// ParseOptional parses an optional decimal string; empty / "-" / "N/A" / "null" returns None.
func ParseOptional(raw string) (OptionalDecimal, error) {
	s := strings.TrimSpace(raw)
	if s == "" || s == "-" || strings.EqualFold(s, "na") || strings.EqualFold(s, "n/a") || strings.EqualFold(s, "null") {
		return None(), nil
	}
	d, err := Parse(s)
	if err != nil {
		return None(), err
	}
	return Some(d), nil
}

// String renders the decimal string or "UNKNOWN" if unset.
func (o OptionalDecimal) String() string {
	if !o.Set {
		return "UNKNOWN"
	}
	return o.Value.String()
}

// MarshalJSON encodes unset values as JSON null and set values as exact decimal strings.
func (o OptionalDecimal) MarshalJSON() ([]byte, error) {
	if !o.Set {
		return []byte("null"), nil
	}
	return json.Marshal(o.Value.String())
}

// UnmarshalJSON decodes JSON null into None and JSON string into Some(Decimal).
func (o *OptionalDecimal) UnmarshalJSON(data []byte) error {
	trimmed := bytes.TrimSpace(data)
	if bytes.Equal(trimmed, []byte("null")) {
		*o = None()
		return nil
	}
	var d Decimal
	if err := d.UnmarshalJSON(trimmed); err != nil {
		return err
	}
	*o = Some(d)
	return nil
}
