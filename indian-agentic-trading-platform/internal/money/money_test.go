package money

import (
	"errors"
	"math"
	"testing"
	"testing/quick"
)

func TestParsePaise(t *testing.T) {
	ok := map[string]Paise{"0": 0, "100": 10000, "100.5": 10050, "100.05": 10005, "-1.01": -101, "0.01": 1}
	for in, want := range ok {
		got, err := ParsePaise(in)
		if err != nil || got != want {
			t.Errorf("ParsePaise(%q) = %d, %v; want %d", in, got, err, want)
		}
	}
	bad := map[string]error{
		"": ErrSyntax, ".5": ErrSyntax, "1.": ErrSyntax, "01": ErrSyntax, "1e2": ErrSyntax, "+1": ErrSyntax,
		"-0": ErrSyntax, "1.005": ErrPrecision, " 1": ErrSyntax, "1,000": ErrSyntax, "NaN": ErrSyntax,
		"92233720368547758.08": ErrOverflow,
	}
	for in, want := range bad {
		if _, err := ParsePaise(in); !errors.Is(err, want) {
			t.Errorf("ParsePaise(%q) err = %v; want %v", in, err, want)
		}
	}
}

func TestFormatRoundTrip(t *testing.T) {
	f := func(v int64) bool {
		p := Paise(v)
		got, err := ParsePaise(p.String())
		return err == nil && got == p
	}
	if err := quick.Check(f, nil); err != nil {
		t.Fatal(err)
	}
	if s := Paise(math.MinInt64).String(); s != "-92233720368547758.08" {
		t.Fatalf("MinInt64 formatted as %s", s)
	}
	if s := Micro(-5).String(); s != "-0.0005" {
		t.Fatalf("Micro(-5) = %s", s)
	}
}

func TestCheckedArithmetic(t *testing.T) {
	if _, err := Add(math.MaxInt64, 1); !errors.Is(err, ErrOverflow) {
		t.Error("Add overflow not detected")
	}
	if _, err := Sub(math.MinInt64, 1); !errors.Is(err, ErrOverflow) {
		t.Error("Sub overflow not detected")
	}
	if _, err := MulQty(math.MaxInt64/2, 3); !errors.Is(err, ErrOverflow) {
		t.Error("MulQty overflow not detected")
	}
	if _, err := MulQty(100, -1); err == nil {
		t.Error("negative quantity accepted")
	}
	if n, err := MulQty(10005, 10); err != nil || n != 100050 {
		t.Errorf("MulQty = %d, %v", n, err)
	}
	f := func(a, b int32) bool {
		s, err := Add(Paise(a), Paise(b))
		d, err2 := Sub(s, Paise(b))
		return err == nil && err2 == nil && d == Paise(a)
	}
	if err := quick.Check(f, nil); err != nil {
		t.Fatal(err)
	}
}

func TestRounding(t *testing.T) {
	cases := []struct {
		m    Micro
		r    Rounding
		want Paise
	}{
		{150, RoundHalfUp, 2}, {250, RoundHalfUp, 3}, {149, RoundHalfUp, 1}, {-150, RoundHalfUp, -2},
		{150, RoundHalfEven, 2}, {250, RoundHalfEven, 2}, {350, RoundHalfEven, 4}, {-250, RoundHalfEven, -2},
		{199, RoundDown, 1}, {-199, RoundDown, -1}, {101, RoundUp, 2}, {-101, RoundUp, -2}, {200, RoundUp, 2},
	}
	for _, c := range cases {
		got, err := c.m.ToPaise(c.r)
		if err != nil || got != c.want {
			t.Errorf("Micro(%d).ToPaise(%s) = %d, %v; want %d", c.m, c.r, got, err, c.want)
		}
	}
	if _, err := Micro(1).ToPaise("nearest"); err == nil {
		t.Error("unknown rounding rule accepted")
	}
}

func TestRateOf(t *testing.T) {
	// 0.1% of INR 1,000.50 (100050 paise) = INR 1.0005 = 10005 micro, exact.
	got, err := RateOf(100050, 1000, RoundHalfUp)
	if err != nil || got != 10005 {
		t.Fatalf("RateOf = %d, %v", got, err)
	}
	// 0.00297% (29.7 ppm is not integral; 30 ppm used here) of 100050 paise = 300.15 micro -> 300.
	got, err = RateOf(100050, 30, RoundHalfUp)
	if err != nil || got != 300 {
		t.Fatalf("RateOf = %d, %v", got, err)
	}
	if _, err := RateOf(math.MaxInt64, 2, RoundDown); !errors.Is(err, ErrOverflow) {
		t.Error("RateOf overflow not detected")
	}
}

func TestTickAndMid(t *testing.T) {
	if !OnTick(10005, 5) || OnTick(10003, 5) || OnTick(0, 5) || OnTick(10, 0) {
		t.Error("OnTick wrong")
	}
	// bid 100.00 ask 100.05 -> midpoint 100.025 = 20005 half-paise, kept exact.
	if h, err := MidHalfPaise(10000, 10005); err != nil || h != 20005 {
		t.Errorf("MidHalfPaise = %d, %v", h, err)
	}
}
