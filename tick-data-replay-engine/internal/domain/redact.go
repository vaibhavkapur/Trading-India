package domain

import (
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"time"
)

// IST is Asia/Kolkata (UTC+05:30), used for Indian market session rules and effective dates.
// All persisted timestamps remain UTC.
var IST = time.FixedZone("Asia/Kolkata", 5*3600+30*60)

var (
	secretKVRE = regexp.MustCompile(`(?i)(api[_-]?key|api[_-]?secret|access[_-]?token|refresh[_-]?token|authorization|password|bearer|client[_-]?id|account[_-]?id|ucc)\s*[:=]\s*("[^"]*"|'[^']*'|[^\s,;]+)`)
	jwtRE      = regexp.MustCompile(`eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}`)
	panRE      = regexp.MustCompile(`\b[A-Z]{5}[0-9]{4}[A-Z]\b`)
)

// Redact strips sensitive tokens, credentials, JWTs, PAN-like strings, and account IDs from diagnostics.
func Redact(s string) string {
	if s == "" {
		return ""
	}
	s = jwtRE.ReplaceAllString(s, "[REDACTED_JWT]")
	s = secretKVRE.ReplaceAllString(s, "$1=[REDACTED]")
	s = panRE.ReplaceAllString(s, "[REDACTED_ID]")
	return s
}

// ParsePaise converts a non-negative INR decimal string (up to 2 decimal places) to exact int64 paise.
// Rejects negative numbers, NaN/Inf, scientific notation, or sub-paise precision loss.
func ParsePaise(raw string) (int64, error) {
	raw = strings.TrimSpace(raw)
	if raw == "" || len(raw) > 24 {
		return 0, NewError(ErrInvalidInput, "invalid INR decimal string")
	}
	if strings.HasPrefix(raw, "-") || strings.HasPrefix(raw, "+") {
		return 0, NewError(ErrInvalidInput, "INR price must be unsigned non-negative")
	}
	wholeStr, fracStr, hasDot := strings.Cut(raw, ".")
	if hasDot && strings.Contains(fracStr, ".") {
		return 0, NewError(ErrInvalidInput, "multiple decimal points in INR value")
	}
	if wholeStr == "" {
		wholeStr = "0"
	}
	for _, r := range wholeStr {
		if r < '0' || r > '9' {
			return 0, NewError(ErrInvalidInput, "non-digit in whole INR amount")
		}
	}
	for _, r := range fracStr {
		if r < '0' || r > '9' {
			return 0, NewError(ErrInvalidInput, "non-digit in fractional INR amount")
		}
	}
	if len(fracStr) > 2 {
		// Reject significant excess digits rather than silently rounding.
		for _, r := range fracStr[2:] {
			if r != '0' {
				return 0, NewError(ErrInvalidInput, "sub-paise precision cannot be represented in int64 paise")
			}
		}
		fracStr = fracStr[:2]
	}
	for len(fracStr) < 2 {
		fracStr += "0"
	}
	whole, err := strconv.ParseInt(wholeStr, 10, 64)
	if err != nil {
		return 0, WrapError(ErrInvalidInput, "INR whole amount overflow", err)
	}
	frac, err := strconv.ParseInt(fracStr, 10, 64)
	if err != nil {
		return 0, WrapError(ErrInvalidInput, "INR fraction parse error", err)
	}
	if whole > (1<<62)/100 {
		return 0, NewError(ErrInvalidInput, "INR amount overflow")
	}
	return whole*100 + frac, nil
}

// FormatPaise formats exact int64 paise into a canonical INR string (e.g. 245005 -> "2450.05").
func FormatPaise(paise int64) string {
	sign := ""
	if paise < 0 {
		sign = "-"
		paise = -paise
	}
	return fmt.Sprintf("%s%d.%02d", sign, paise/100, paise%100)
}

// SessionDateIST returns the YYYY-MM-DD exchange trading date in Asia/Kolkata for a UTC timestamp.
func SessionDateIST(t time.Time) string {
	return t.In(IST).Format(time.DateOnly)
}

// IsRegularEquitySessionIST reports whether t falls within NSE/BSE continuous cash equity trading
// hours (09:15:00 to 15:30:00 Asia/Kolkata, Monday–Friday).
func IsRegularEquitySessionIST(t time.Time) bool {
	ist := t.In(IST)
	wd := ist.Weekday()
	if wd == time.Saturday || wd == time.Sunday {
		return false
	}
	sec := ist.Hour()*3600 + ist.Minute()*60 + ist.Second()
	const openSec = 9*3600 + 15*60
	const closeSec = 15*3600 + 30*60
	return sec >= openSec && sec <= closeSec
}
