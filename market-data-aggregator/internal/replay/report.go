package replay

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"math/rand/v2"
	"runtime"
	"time"

	"trading-india/market-data-aggregator/internal/market"
)

const LoadSeed = 24
const LoadFrames = 4096

type Workload struct {
	Seed            int     `json:"seed"`
	Frames          int     `json:"frames"`
	DrainEvery      int     `json:"drain_every_frames"`
	Capacity        int     `json:"queue_capacity"`
	Enqueued        int     `json:"enqueued"`
	Dropped         int     `json:"dropped"`
	Rejected        int     `json:"rejected"`
	Digest          string  `json:"result_sha256"`
	DurationNS      int64   `json:"duration_ns"`
	FramesPerSecond float64 `json:"frames_per_second"`
}
type Report struct {
	Version      string            `json:"schema_version"`
	BrokerChecks string            `json:"broker_checks"`
	Assumptions  []string          `json:"assumptions"`
	Environment  map[string]string `json:"environment"`
	Replay       Result            `json:"replay"`
	ReplayNS     int64             `json:"replay_duration_ns"`
	Load         []Workload        `json:"load"`
}

func Measure(ctx context.Context, b Bundle, drainEvery int) (Workload, error) {
	if drainEvery < 1 {
		return Workload{}, market.Invalid
	}
	r, err := New(b)
	if err != nil {
		return Workload{}, err
	}
	srcs := SourceNames()
	frames := map[string]string{"dhan": "dhan.bin", "groww": "groww.json", "upstox": "upstox.pb", "zerodha": "kite.bin"}
	for _, src := range srcs {
		if err := r.Apply(ctx, Step{Op: "connect", Source: src, Generation: 1}); err != nil {
			return Workload{}, err
		}
	}
	rng := rand.New(rand.NewPCG(LoadSeed, 1))
	start := time.Now()
	for i := 1; i <= LoadFrames; i++ {
		src := srcs[rng.IntN(len(srcs))]
		if err := r.Apply(ctx, Step{Op: "frame", MS: int64(i), Source: src, Generation: 1, Frame: frames[src]}); err != nil {
			return Workload{}, err
		}
		if i%drainEvery == 0 {
			if err := r.Apply(ctx, Step{Op: "drain", MS: int64(i)}); err != nil {
				return Workload{}, err
			}
		}
	}
	result, err := r.Finish()
	if err != nil {
		return Workload{}, err
	}
	elapsed := time.Since(start)
	w := Workload{Seed: LoadSeed, Frames: LoadFrames, DrainEvery: drainEvery, Capacity: b.Config.Capacity, DurationNS: elapsed.Nanoseconds(), FramesPerSecond: float64(LoadFrames) / elapsed.Seconds()}
	for _, c := range result.Metrics {
		w.Enqueued += c.Accepted
		w.Dropped += c.Dropped
		for _, n := range c.Errors {
			w.Rejected += n
		}
	}
	data, err := json.Marshal(result)
	if err != nil {
		return Workload{}, err
	}
	digest := sha256.Sum256(data)
	w.Digest = hex.EncodeToString(digest[:])
	return w, nil
}
func ValidateReport(ctx context.Context, b Bundle) (Report, error) {
	start := time.Now()
	result, err := Run(ctx, b)
	if err != nil {
		return Report{}, err
	}
	report := Report{Version: "mda.validation_report/v1", BrokerChecks: "unverified", Replay: result, ReplayNS: time.Since(start).Nanoseconds(),
		Environment: map[string]string{"go": runtime.Version(), "os": runtime.GOOS, "arch": runtime.GOARCH},
		Assumptions: []string{"Embedded synthetic fixture v1 only; trusted mock gateway handles.", "NSE and BSE cash equity; integer INR paise and whole shares.", "One connection per source, one instrument per subscription batch.", "Retention uses simulated receive time; exported synthetic reports require explicit deletion.", "Load timings use the local monotonic wall clock; result digests exclude timings."}}
	for _, n := range []int{1, 8} {
		w, err := Measure(ctx, b, n)
		if err != nil {
			return Report{}, err
		}
		report.Load = append(report.Load, w)
	}
	return report, nil
}
