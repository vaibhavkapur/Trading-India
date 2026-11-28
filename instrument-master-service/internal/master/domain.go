// Package master implements the v1 fixture registry. Dates are ISO local exchange days.
package master

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const Version = 1

var Brokers = []string{"dhan", "groww", "upstox", "zerodha"}
var nameRE = regexp.MustCompile(`^[A-Z0-9][A-Z0-9&._-]{0,63}$`)
var tokenRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9&|._:-]{0,127}$`)
var isinRE = regexp.MustCompile(`^[A-Z]{2}[A-Z0-9]{9}[0-9]$`)
var decimalRE = regexp.MustCompile(`^[0-9]{1,12}(\.[0-9]{1,8})?$`)

type Fault struct {
	Code    string `json:"code"`
	Message string `json:"message"`
}

func (e *Fault) Error() string    { return e.Code + ": " + e.Message }
func fail(code, msg string) error { return &Fault{code, msg} }
func invalid(msg string) error    { return fail("INVALID_INPUT", msg) }
func Code(err error) string {
	var e *Fault
	if errors.As(err, &e) {
		return e.Code
	}
	return "SOURCE_UNAVAILABLE"
}
func ValidDate(s string) bool {
	_, e := time.Parse(time.DateOnly, s)
	return e == nil && len(s) == 10 && s[:4] != "0000"
}
func Today(t time.Time) string { return t.In(time.FixedZone("IST", 19800)).Format(time.DateOnly) }
func digest(b []byte) string   { h := sha256.Sum256(b); return hex.EncodeToString(h[:]) }

// ISIN check digit uses Luhn over the expanded alphanumeric identifier.
func validISIN(s string) bool {
	if !isinRE.MatchString(s) {
		return false
	}
	var digits strings.Builder
	for _, c := range s {
		if c >= 'A' {
			digits.WriteString(strconv.Itoa(int(c-'A') + 10))
		} else {
			digits.WriteRune(c)
		}
	}
	expanded := digits.String()
	sum := 0
	for i := len(expanded) - 1; i >= 0; i-- {
		n := int(expanded[i] - '0')
		if (len(expanded)-1-i)%2 == 1 {
			n *= 2
			n = n/10 + n%10
		}
		sum += n
	}
	return sum%10 == 0
}

// decimal canonicalizes a positive base-10 value. shift moves the decimal point
// left (Upstox fixture ticks are in paise). No floating point enters the registry.
func decimal(s string, shift int) (string, error) {
	if !decimalRE.MatchString(s) {
		return "", invalid("invalid decimal precision or syntax")
	}
	a, b, _ := strings.Cut(s, ".")
	digits := strings.Repeat("0", shift) + a + b
	cut := len(digits) - len(b) - shift
	whole := strings.TrimLeft(digits[:cut], "0")
	if whole == "" {
		whole = "0"
	}
	frac := strings.TrimRight(digits[cut:], "0")
	if frac != "" {
		return whole + "." + frac, nil
	}
	if whole == "0" {
		return "", invalid("decimal must be positive")
	}
	return whole, nil
}

type Spec struct {
	Tick string `json:"tick_inr"`
	Lot  int64  `json:"lot_units"`
}
type Instrument struct {
	ID       string `json:"id"`
	Exchange string `json:"exchange"`
	Segment  string `json:"segment"`
	Symbol   string `json:"symbol"`
	Series   string `json:"series"`
	ISIN     string `json:"isin,omitempty"`
	Expiry   string `json:"expiry,omitempty"`
	Strike   string `json:"strike_inr,omitempty"`
	Right    string `json:"right,omitempty"`
	Spec     Spec   `json:"contract_spec"`
}
type Row struct {
	Broker     string     `json:"broker"`
	Token      string     `json:"token"`
	Instrument Instrument `json:"instrument"`
}
type raw struct {
	exchange, kind, series, symbol, isin, expiry, strike, token, tick, lot string
	tickShift                                                              int
}

func normalize(broker string, r raw) (Row, error) {
	i := Instrument{Exchange: r.exchange, Symbol: r.symbol, Series: r.series, ISIN: r.isin, Expiry: r.expiry}
	if i.Exchange != "NSE" && i.Exchange != "BSE" {
		return Row{}, fail("UNSUPPORTED_CAPABILITY", "unsupported exchange")
	}
	if !nameRE.MatchString(i.Symbol) || !nameRE.MatchString(i.Series) || !tokenRE.MatchString(r.token) {
		return Row{}, invalid("invalid symbol, series or token")
	}
	if i.ISIN != "" && !validISIN(i.ISIN) {
		return Row{}, invalid("invalid ISIN syntax or check digit")
	}
	tick, e := decimal(r.tick, r.tickShift)
	if e != nil {
		return Row{}, fmt.Errorf("tick: %w", e)
	}
	lot, e := strconv.ParseInt(r.lot, 10, 64)
	if e != nil || lot <= 0 {
		return Row{}, invalid("lot must be a positive integer")
	}
	i.Spec = Spec{tick, lot}
	switch r.kind {
	case "EQ", "BE":
		i.Segment = "CASH"
		if i.Expiry != "" || !emptyStrike(r.strike) {
			return Row{}, invalid("cash row carries derivative fields")
		}
	case "FUT", "CE", "PE":
		if i.Exchange != "NSE" || i.Symbol != "FIXINDEX" {
			return Row{}, fail("UNSUPPORTED_CAPABILITY", "fixture derivatives cover NSE FIXINDEX only")
		}
		if !ValidDate(i.Expiry) {
			return Row{}, invalid("invalid expiry")
		}
		i.Segment = "FUT"
		if r.kind != "FUT" {
			i.Segment = "OPT"
			i.Right = r.kind
			i.Strike, e = decimal(r.strike, 0)
			if e != nil {
				return Row{}, fmt.Errorf("strike: %w", e)
			}
		} else if !emptyStrike(r.strike) {
			return Row{}, invalid("future carries strike")
		}
	default:
		return Row{}, fail("UNSUPPORTED_CAPABILITY", "unsupported instrument type")
	}
	return Row{broker, r.token, i}, nil
}
func emptyStrike(s string) bool {
	return s == "" || (decimalRE.MatchString(s) && strings.Trim(s, "0.") == "")
}
func (i Instrument) key() string {
	identity := "sym-" + i.Symbol
	if i.Segment == "CASH" && i.ISIN != "" {
		identity = "isin-" + i.ISIN
	}
	parts := []string{"im1", i.Exchange, i.Segment, i.Series, identity}
	if i.Expiry != "" {
		parts = append(parts, i.Expiry)
	}
	if i.Right != "" {
		parts = append(parts, i.Strike, i.Right)
	}
	return strings.Join(parts, ":")
}

func validID(id string) bool {
	if len(id) > 256 {
		return false
	}
	parts := strings.Split(id, ":")
	if len(parts) < 5 || parts[0] != "im1" || (parts[1] != "NSE" && parts[1] != "BSE") || !nameRE.MatchString(parts[3]) {
		return false
	}
	symbol, hasSymbol := strings.CutPrefix(parts[4], "sym-")
	if hasSymbol && !nameRE.MatchString(symbol) {
		return false
	}
	switch parts[2] {
	case "CASH":
		isin, hasISIN := strings.CutPrefix(parts[4], "isin-")
		return len(parts) == 5 && (hasSymbol || (hasISIN && validISIN(isin)))
	case "FUT", "OPT":
		if !hasSymbol || len(parts) < 6 || !ValidDate(parts[5]) {
			return false
		}
		if parts[2] == "FUT" {
			return len(parts) == 6
		}
		if len(parts) != 8 || (parts[7] != "CE" && parts[7] != "PE") {
			return false
		}
		strike, e := decimal(parts[6], 0)
		return e == nil && strike == parts[6]
	default:
		return false
	}
}
