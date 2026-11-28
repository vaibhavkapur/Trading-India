package stats

import "sort"

// Paired summarises paired differences d_i = a_i - b_i, where a_i and b_i were
// observed in the same slot. Pairing removes whatever both observations share
// (time of day, local load), so it is far more sensitive than comparing two
// unpaired percentiles.
type Paired struct {
	Pairs int64
	// MedianNs is the median difference (nearest rank); nil without pairs.
	MedianNs *int64
	// CILowNs and CIHighNs bound the median difference at ConfidenceLevel;
	// nil when the sample is too small.
	CILowNs  *int64
	CIHighNs *int64
	// Negative, Positive and Zero count the signs of the differences.
	Negative, Positive, Zero int64
}

// PairedDiff computes the exact median of the differences and its
// order-statistic confidence interval. It does not modify diffs.
func PairedDiff(diffs []int64) Paired {
	p := Paired{Pairs: int64(len(diffs))}
	if len(diffs) == 0 {
		return p
	}
	s := append([]int64(nil), diffs...)
	sort.Slice(s, func(i, j int) bool { return s[i] < s[j] })
	for _, d := range s {
		switch {
		case d < 0:
			p.Negative++
		case d > 0:
			p.Positive++
		default:
			p.Zero++
		}
	}
	n := int64(len(s))
	m := s[NearestRank(n, 0.5)-1]
	p.MedianNs = &m
	lo, hi := QuantileCIRanks(n, 0.5, ConfidenceLevel)
	if lo > 0 {
		v := s[lo-1]
		p.CILowNs = &v
	}
	if hi > 0 {
		v := s[hi-1]
		p.CIHighNs = &v
	}
	return p
}

// Conclusive reports whether the confidence interval of the median difference
// excludes zero, and the sign of the difference when it does.
func (p Paired) Conclusive() (sign int, ok bool) {
	if p.CILowNs == nil || p.CIHighNs == nil {
		return 0, false
	}
	switch {
	case *p.CILowNs > 0:
		return 1, true
	case *p.CIHighNs < 0:
		return -1, true
	}
	return 0, false
}
