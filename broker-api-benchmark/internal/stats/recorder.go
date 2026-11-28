// Package stats turns observations into percentile summaries with explicit
// confidence caveats. Percentiles come from an HDR histogram; confidence
// intervals are distribution-free and deterministic (no resampling).
package stats

import (
	"math"

	hdr "github.com/HdrHistogram/hdrhistogram-go"

	"github.com/vaibhavkapur/trading-india/broker-api-benchmark/internal/domain"
)

const (
	// SignificantFigures is the HDR precision: a reported quantile is within
	// 0.1% of the recorded value.
	SignificantFigures = 3
	// ConfidenceLevel is used for every interval in a report.
	ConfidenceLevel = 0.95
	// MinTailSamples is how many observations must lie on each side of a
	// quantile before the estimate is called reliable.
	MinTailSamples = 5

	lowestNs = int64(1_000) // 1 microsecond
	// LatencyMaxNs bounds latency-like metrics (2 minutes).
	LatencyMaxNs = int64(120_000_000_000)
	// AgeMaxNs bounds age-like metrics (24 hours).
	AgeMaxNs = int64(86_400_000_000_000)
)

// Recorder accumulates one metric. It is not safe for concurrent use.
type Recorder struct {
	metric     string
	h          *hdr.Histogram
	highest    int64
	min, max   int64
	negative   int64
	outOfRange int64
}

// NewRecorder creates a recorder for values in [0, highestNs] nanoseconds.
func NewRecorder(metric string, highestNs int64) *Recorder {
	return &Recorder{metric: metric, h: hdr.New(lowestNs, highestNs, SignificantFigures), highest: highestNs}
}

// Record adds one observation in nanoseconds. Negative and out-of-range values
// are counted and excluded; they are never clamped into the histogram.
func (r *Recorder) Record(ns int64) {
	switch {
	case ns < 0:
		r.negative++
		return
	case ns > r.highest:
		r.outOfRange++
		return
	}
	if err := r.h.RecordValue(ns); err != nil {
		r.outOfRange++
		return
	}
	if r.h.TotalCount() == 1 || ns < r.min {
		r.min = ns
	}
	if ns > r.max {
		r.max = ns
	}
}

// Count is the number of recorded observations.
func (r *Recorder) Count() int64 { return r.h.TotalCount() }

// valueAtRank returns the rank-th smallest recorded value (1-based) at
// histogram precision, clamped to the exact extremes.
func (r *Recorder) valueAtRank(rank int64) int64 {
	n := r.h.TotalCount()
	v := r.h.ValueAtPercentile(100 * float64(rank) / float64(n))
	if v > r.max {
		v = r.max
	}
	if v < r.min {
		v = r.min
	}
	return v
}

// Summary computes p50, p95 and p99 with confidence intervals.
func (r *Recorder) Summary() domain.PercentileSummary {
	n := r.h.TotalCount()
	s := domain.PercentileSummary{
		SchemaVersion:      domain.SchemaPercentileSummary,
		Metric:             r.metric,
		Unit:               "ns",
		Count:              n,
		ConfidenceLevel:    ConfidenceLevel,
		SignificantFigures: SignificantFigures,
		ExcludedNegative:   r.negative,
		ExcludedOutOfRange: r.outOfRange,
	}
	s.P50, s.P95, s.P99 = r.quantile(0.50), r.quantile(0.95), r.quantile(0.99)
	if n == 0 {
		return s
	}
	minV, maxV := r.min, r.max
	mean := int64(math.Round(r.h.Mean()))
	if mean < minV {
		mean = minV
	}
	if mean > maxV {
		mean = maxV
	}
	s.MinNs, s.MaxNs, s.MeanNs = &minV, &maxV, &mean
	return s
}

func (r *Recorder) quantile(p float64) domain.QuantileEstimate {
	n := r.h.TotalCount()
	q := domain.QuantileEstimate{Quantile: p}
	if n == 0 {
		q.Caveat = "no_samples"
		return q
	}
	v := r.valueAtRank(NearestRank(n, p))
	q.ValueNs = &v
	lo, hi := QuantileCIRanks(n, p, ConfidenceLevel)
	if lo > 0 {
		x := r.valueAtRank(lo)
		q.CILowNs = &x
	}
	if hi > 0 {
		x := r.valueAtRank(hi)
		q.CIHighNs = &x
	}
	need := MinSamplesFor(p)
	switch {
	case n < need:
		q.Caveat = "insufficient_samples"
	case q.CILowNs == nil || q.CIHighNs == nil:
		q.Caveat = "confidence_interval_unattainable"
	default:
		q.Reliable = true
	}
	return q
}

// NearestRank is the 1-based rank of the p-quantile by the nearest-rank
// definition: the smallest rank r with r/n >= p.
func NearestRank(n int64, p float64) int64 {
	r := int64(math.Ceil(p*float64(n) - 1e-9))
	if r < 1 {
		r = 1
	}
	if r > n {
		r = n
	}
	return r
}

// MinSamplesFor is the sample size at which MinTailSamples observations are
// expected on each side of the p-quantile.
func MinSamplesFor(p float64) int64 {
	tail := math.Min(p, 1-p)
	return int64(math.Ceil(MinTailSamples/tail - 1e-9))
}

// QuantileCIRanks returns the 1-based order-statistic ranks (lo, hi) such that
// the interval [X(lo), X(hi)] covers the p-quantile with probability at least
// conf, for any continuous distribution. A rank of 0 means that bound cannot
// be attained with n samples.
//
// With B ~ Binomial(n, p) counting samples below the quantile, X(lo) exceeds
// the quantile when B <= lo-1 and X(hi) falls short of it when B >= hi; each
// tail is limited to (1-conf)/2.
func QuantileCIRanks(n int64, p, conf float64) (lo, hi int64) {
	if n <= 0 || p <= 0 || p >= 1 {
		return 0, 0
	}
	alpha2 := (1 - conf) / 2
	lnN, _ := math.Lgamma(float64(n) + 1)
	logP, logQ := math.Log(p), math.Log1p(-p)
	cum := 0.0
	for k := int64(0); k <= n; k++ {
		a, _ := math.Lgamma(float64(k) + 1)
		b, _ := math.Lgamma(float64(n-k) + 1)
		cum += math.Exp(lnN - a - b + float64(k)*logP + float64(n-k)*logQ)
		if cum <= alpha2 {
			lo = k + 1 // P(B <= lo-1) <= alpha/2
		}
		if hi == 0 && cum >= 1-alpha2 {
			if k+1 <= n {
				hi = k + 1 // P(B >= hi) <= alpha/2
			}
			break
		}
	}
	return lo, hi
}

// Wilson returns the Wilson score interval for a proportion k/n at the given
// confidence level. ok is false when n is zero.
func Wilson(k, n int64, conf float64) (lo, hi float64, ok bool) {
	if n <= 0 {
		return 0, 0, false
	}
	z := normalQuantile(1 - (1-conf)/2)
	nn, p := float64(n), float64(k)/float64(n)
	denom := 1 + z*z/nn
	centre := (p + z*z/(2*nn)) / denom
	half := z * math.Sqrt(p*(1-p)/nn+z*z/(4*nn*nn)) / denom
	return math.Max(0, centre-half), math.Min(1, centre+half), true
}

// normalQuantile is the inverse standard normal CDF (Acklam's rational
// approximation, relative error below 1.2e-9).
func normalQuantile(p float64) float64 {
	a := [...]float64{-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00}
	b := [...]float64{-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01, -1.328068155288572e+01}
	c := [...]float64{-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00}
	d := [...]float64{7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00}
	const low = 0.02425
	switch {
	case p <= 0:
		return math.Inf(-1)
	case p >= 1:
		return math.Inf(1)
	case p < low:
		q := math.Sqrt(-2 * math.Log(p))
		return (((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q + c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q + 1)
	case p > 1-low:
		q := math.Sqrt(-2 * math.Log(1-p))
		return -(((((c[0]*q+c[1])*q+c[2])*q+c[3])*q+c[4])*q + c[5]) / ((((d[0]*q+d[1])*q+d[2])*q+d[3])*q + 1)
	}
	q := p - 0.5
	r := q * q
	return (((((a[0]*r+a[1])*r+a[2])*r+a[3])*r+a[4])*r + a[5]) * q / (((((b[0]*r+b[1])*r+b[2])*r+b[3])*r+b[4])*r + 1)
}
