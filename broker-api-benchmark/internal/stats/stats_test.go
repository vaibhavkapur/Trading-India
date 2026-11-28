package stats

import (
	"math"
	"math/rand/v2"
	"sort"
	"testing"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

const ms = int64(1_000_000)

func within(t *testing.T, name string, got *int64, want int64, relTol float64) {
	t.Helper()
	if got == nil {
		t.Fatalf("%s is nil, want %d", name, want)
	}
	if diff := math.Abs(float64(*got - want)); diff > relTol*float64(want) {
		t.Fatalf("%s = %d, want %d within %.2f%%", name, *got, want, relTol*100)
	}
}

func TestEmptyRecorderReportsUnknownNotZero(t *testing.T) {
	s := NewRecorder(domain.MetricQuoteAge, AgeMaxNs).Summary()
	if s.Count != 0 {
		t.Fatalf("count %d", s.Count)
	}
	if s.MinNs != nil || s.MaxNs != nil || s.MeanNs != nil {
		t.Fatal("empty summary must not report min/max/mean")
	}
	for _, q := range []domain.QuantileEstimate{s.P50, s.P95, s.P99} {
		if q.ValueNs != nil || q.CILowNs != nil || q.CIHighNs != nil || q.Reliable {
			t.Fatalf("empty quantile %v must be unknown", q.Quantile)
		}
		if q.Caveat != "no_samples" {
			t.Fatalf("caveat %q", q.Caveat)
		}
	}
}

func TestConstantDistributionIsExact(t *testing.T) {
	r := NewRecorder(domain.MetricRTT, LatencyMaxNs)
	for i := 0; i < 600; i++ {
		r.Record(42 * ms)
	}
	s := r.Summary()
	for name, q := range map[string]domain.QuantileEstimate{"p50": s.P50, "p95": s.P95, "p99": s.P99} {
		if q.ValueNs == nil || *q.ValueNs != 42*ms {
			t.Fatalf("%s = %v, want exactly %d", name, q.ValueNs, 42*ms)
		}
		if !q.Reliable {
			t.Fatalf("%s should be reliable with 600 samples", name)
		}
	}
	if *s.MinNs != 42*ms || *s.MaxNs != 42*ms || *s.MeanNs != 42*ms {
		t.Fatalf("min/max/mean = %d/%d/%d", *s.MinNs, *s.MaxNs, *s.MeanNs)
	}
}

// Quantiles follow the nearest-rank definition to HDR precision.
func TestQuantilesMatchNearestRank(t *testing.T) {
	rng := rand.New(rand.NewPCG(7, 11))
	for _, n := range []int{1, 2, 7, 150, 600, 5000} {
		r := NewRecorder(domain.MetricRTT, LatencyMaxNs)
		vals := make([]int64, n)
		for i := range vals {
			// Log-uniform between 100 microseconds and 2 seconds.
			vals[i] = int64(1e5 * math.Pow(2e4, rng.Float64()))
			r.Record(vals[i])
		}
		sort.Slice(vals, func(i, j int) bool { return vals[i] < vals[j] })
		s := r.Summary()
		if *s.MinNs != vals[0] || *s.MaxNs != vals[n-1] {
			t.Fatalf("n=%d: min/max not exact", n)
		}
		for _, c := range []struct {
			p float64
			q domain.QuantileEstimate
		}{{0.5, s.P50}, {0.95, s.P95}, {0.99, s.P99}} {
			want := vals[NearestRank(int64(n), c.p)-1]
			within(t, "quantile", c.q.ValueNs, want, 0.001)
		}
	}
}

func TestReliabilityThresholds(t *testing.T) {
	if got := MinSamplesFor(0.5); got != 10 {
		t.Fatalf("MinSamplesFor(0.5) = %d, want 10", got)
	}
	if got := MinSamplesFor(0.95); got != 100 {
		t.Fatalf("MinSamplesFor(0.95) = %d, want 100", got)
	}
	if got := MinSamplesFor(0.99); got != 500 {
		t.Fatalf("MinSamplesFor(0.99) = %d, want 500", got)
	}
	r := NewRecorder(domain.MetricRTT, LatencyMaxNs)
	for i := 1; i <= 150; i++ {
		r.Record(int64(i) * ms)
	}
	s := r.Summary()
	if !s.P50.Reliable || !s.P95.Reliable {
		t.Fatal("p50 and p95 should be reliable at n=150")
	}
	if s.P99.Reliable || s.P99.Caveat != "insufficient_samples" {
		t.Fatalf("p99 at n=150: reliable=%v caveat=%q, want an insufficient_samples caveat", s.P99.Reliable, s.P99.Caveat)
	}
	if s.P99.ValueNs == nil {
		t.Fatal("an unreliable estimate is still reported, with its caveat")
	}
}

func TestNegativeAndOutOfRangeAreExcludedNotClamped(t *testing.T) {
	r := NewRecorder(domain.MetricQuoteAge, AgeMaxNs)
	r.Record(-5 * ms)
	r.Record(AgeMaxNs + 1)
	r.Record(10 * ms)
	s := r.Summary()
	if s.Count != 1 || s.ExcludedNegative != 1 || s.ExcludedOutOfRange != 1 {
		t.Fatalf("count=%d negative=%d out_of_range=%d", s.Count, s.ExcludedNegative, s.ExcludedOutOfRange)
	}
	if *s.MinNs != 10*ms || *s.MaxNs != 10*ms {
		t.Fatal("excluded values leaked into min/max")
	}
}

func TestNearestRank(t *testing.T) {
	for _, c := range []struct {
		n    int64
		p    float64
		want int64
	}{{1, 0.5, 1}, {4, 0.3, 2}, {10, 0.5, 5}, {11, 0.5, 6}, {100, 0.95, 95}, {100, 0.99, 99}, {150, 0.99, 149}, {600, 0.99, 594}, {3, 0.99, 3}} {
		if got := NearestRank(c.n, c.p); got != c.want {
			t.Fatalf("NearestRank(%d, %v) = %d, want %d", c.n, c.p, got, c.want)
		}
	}
}

// binomCDF is an independent implementation used to check the CI ranks. It
// builds each log-probability from the previous one instead of using Lgamma.
func binomCDF(k, n int64, p float64) float64 {
	sum, logTerm := 0.0, float64(n)*math.Log(1-p)
	for i := int64(0); i <= k; i++ {
		sum += math.Exp(logTerm)
		logTerm += math.Log(float64(n-i)) - math.Log(float64(i+1)) + math.Log(p) - math.Log(1-p)
	}
	return sum
}

func TestQuantileCIRanksCoverage(t *testing.T) {
	for _, n := range []int64{5, 10, 30, 100, 600} {
		for _, p := range []float64{0.5, 0.95, 0.99} {
			lo, hi := QuantileCIRanks(n, p, 0.95)
			if lo > 0 {
				if tail := binomCDF(lo-1, n, p); tail > 0.025+1e-12 {
					t.Fatalf("n=%d p=%v lo=%d: lower tail %.4f > 0.025", n, p, lo, tail)
				}
				// lo is the largest such rank.
				if tail := binomCDF(lo, n, p); tail <= 0.025 {
					t.Fatalf("n=%d p=%v lo=%d is not the tightest lower rank", n, p, lo)
				}
			} else if tail := binomCDF(0, n, p); tail <= 0.025 {
				t.Fatalf("n=%d p=%v: a lower bound was attainable but not returned", n, p)
			}
			if hi > 0 {
				if tail := 1 - binomCDF(hi-1, n, p); tail > 0.025+1e-12 {
					t.Fatalf("n=%d p=%v hi=%d: upper tail %.4f > 0.025", n, p, hi, tail)
				}
				if hi < lo {
					t.Fatalf("n=%d p=%v: hi %d < lo %d", n, p, hi, lo)
				}
			} else if tail := math.Pow(p, float64(n)); tail <= 0.025 {
				t.Fatalf("n=%d p=%v: an upper bound was attainable but not returned", n, p)
			}
		}
	}
	// Known value: the 95% CI for the median of 10 samples is [X(2), X(9)].
	if lo, hi := QuantileCIRanks(10, 0.5, 0.95); lo != 2 || hi != 9 {
		t.Fatalf("n=10 median CI ranks = [%d, %d], want [2, 9]", lo, hi)
	}
	// p99 of 100 samples has no attainable upper bound: 0.99^100 = 0.366.
	if _, hi := QuantileCIRanks(100, 0.99, 0.95); hi != 0 {
		t.Fatalf("n=100 p99 upper rank = %d, want unattainable", hi)
	}
}

// Empirical coverage of the interval on a skewed distribution.
func TestQuantileCIEmpiricalCoverage(t *testing.T) {
	rng := rand.New(rand.NewPCG(3, 5))
	const n, trials, p = 200, 2000, 0.95
	trueQ := -math.Log(1 - p) // exponential(1) quantile
	lo, hi := QuantileCIRanks(n, p, 0.95)
	if lo == 0 || hi == 0 {
		t.Fatal("interval should be attainable")
	}
	covered := 0
	x := make([]float64, n)
	for i := 0; i < trials; i++ {
		for j := range x {
			x[j] = rng.ExpFloat64()
		}
		sort.Float64s(x)
		if x[lo-1] <= trueQ && trueQ <= x[hi-1] {
			covered++
		}
	}
	if rate := float64(covered) / trials; rate < 0.94 {
		t.Fatalf("empirical coverage %.3f, want at least the nominal 0.95 (minus sampling noise)", rate)
	}
}

func TestPairedDiff(t *testing.T) {
	if p := PairedDiff(nil); p.Pairs != 0 || p.MedianNs != nil || p.CILowNs != nil {
		t.Fatal("no pairs must give unknown, not zero")
	}
	// A constant +100ms difference is detected exactly.
	diffs := make([]int64, 50)
	for i := range diffs {
		diffs[i] = 100 * ms
	}
	p := PairedDiff(diffs)
	if *p.MedianNs != 100*ms || *p.CILowNs != 100*ms || *p.CIHighNs != 100*ms {
		t.Fatalf("median/ci = %d [%d, %d]", *p.MedianNs, *p.CILowNs, *p.CIHighNs)
	}
	if sign, ok := p.Conclusive(); !ok || sign != 1 {
		t.Fatalf("Conclusive() = %d, %v", sign, ok)
	}
	// Symmetric noise around zero is inconclusive.
	rng := rand.New(rand.NewPCG(9, 9))
	noise := make([]int64, 200)
	for i := range noise {
		noise[i] = int64(rng.NormFloat64() * float64(ms))
	}
	if _, ok := PairedDiff(noise).Conclusive(); ok {
		t.Fatal("zero-mean noise must be inconclusive")
	}
	// Too few pairs for an interval.
	few := PairedDiff([]int64{ms, 2 * ms, 3 * ms})
	if few.CILowNs != nil || few.CIHighNs != nil {
		t.Fatal("three pairs cannot support a 95% interval")
	}
	if _, ok := few.Conclusive(); ok {
		t.Fatal("no interval, no conclusion")
	}
	if p := PairedDiff([]int64{-ms, 0, ms, ms}); p.Negative != 1 || p.Zero != 1 || p.Positive != 2 {
		t.Fatalf("signs %d/%d/%d", p.Negative, p.Zero, p.Positive)
	}
}

func TestWilson(t *testing.T) {
	if _, _, ok := Wilson(0, 0, 0.95); ok {
		t.Fatal("n=0 has no interval")
	}
	lo, hi, _ := Wilson(0, 100, 0.95)
	if lo > 1e-12 || math.Abs(hi-0.0370) > 0.0005 {
		t.Fatalf("0/100: [%.4f, %.4f], want [0, 0.0370]", lo, hi)
	}
	lo, hi, _ = Wilson(10, 100, 0.95)
	if math.Abs(lo-0.0552) > 0.0005 || math.Abs(hi-0.1744) > 0.0005 {
		t.Fatalf("10/100: [%.4f, %.4f], want [0.0552, 0.1744]", lo, hi)
	}
	if z := normalQuantile(0.975); math.Abs(z-1.959964) > 1e-5 {
		t.Fatalf("z(0.975) = %v", z)
	}
}
