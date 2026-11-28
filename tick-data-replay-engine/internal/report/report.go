// Package report runs all verification scenarios and throughput benchmarks,
// exporting a machine-readable validation report with environment, assumptions, and checksums.
package report

import (
	"context"
	"encoding/json"
	"fmt"
	"math/rand/v2"
	"os"
	"path/filepath"
	"runtime"
	"time"

	"trading-india/tick-data-replay-engine/internal/adapters"
	"trading-india/tick-data-replay-engine/internal/checkpoint"
	"trading-india/tick-data-replay-engine/internal/clock"
	"trading-india/tick-data-replay-engine/internal/domain"
	"trading-india/tick-data-replay-engine/internal/engine"
	"trading-india/tick-data-replay-engine/internal/fault"
	"trading-india/tick-data-replay-engine/internal/storage"
	"trading-india/tick-data-replay-engine/internal/synth"
)

// ScenarioOutcome records one automated verification scenario proof.
type ScenarioOutcome struct {
	Name    string            `json:"name"`
	Passed  bool              `json:"passed"`
	Details map[string]string `json:"details"`
}

// FormatBenchmark records observed throughput and checksum metrics for one recording format.
type FormatBenchmark struct {
	Format               string  `json:"format"`
	EventCount           int     `json:"event_count"`
	SegmentBytes         int64   `json:"segment_bytes"`
	WriteDurationMS      float64 `json:"write_duration_ms"`
	ReadVerifyDurationMS float64 `json:"read_verify_duration_ms"`
	ReplayDurationMS     float64 `json:"replay_duration_ms"`
	ReplayEventsPerSec   float64 `json:"replay_events_per_sec"`
	ReplayMBPerSec       float64 `json:"replay_mb_per_sec"`
	StreamSHA256         string  `json:"stream_sha256"`
	SegmentSHA256        string  `json:"segment_sha256"`
}

// ValidationReport is the machine-readable output written by `make report`.
type ValidationReport struct {
	SchemaVersion      string                      `json:"schema_version"`
	GeneratedAt        time.Time                   `json:"generated_at"`
	ExecutionMode      domain.ExecutionMode        `json:"execution_mode"`
	SyntheticOnly      bool                        `json:"synthetic_only"`
	BrokerLiveTests    string                      `json:"broker_live_tests"`
	Environment        map[string]string           `json:"environment"`
	Workload           map[string]any              `json:"workload"`
	Scenarios          []ScenarioOutcome           `json:"scenarios"`
	Benchmarks         []FormatBenchmark           `json:"benchmarks"`
	CrossFormatMatch   bool                        `json:"cross_format_checksum_match"`
	Capabilities       []adapters.CapabilityStatus `json:"capabilities"`
	Assumptions        []string                    `json:"assumptions"`
	AllScenariosPassed bool                        `json:"all_scenarios_passed"`
}

// Generate runs all required project verification scenarios + benchmark and returns a ValidationReport.
func Generate(ctx context.Context, manifestPath, faultPlanPath string, benchEvents int, benchSeed int64) (ValidationReport, error) {
	if benchEvents <= 0 {
		benchEvents = 25000
	}
	if benchSeed == 0 {
		benchSeed = 20261128
	}

	manifest, events, err := storage.LoadAllSegments(manifestPath, false)
	if err != nil {
		return ValidationReport{}, err
	}

	scenarios := make([]ScenarioOutcome, 0, 7)

	// Scenario 1: Same manifest produces identical event sequence & stream SHA-256 across repeated runs.
	sc1, baseRes, baseIDs, err := verifyDeterminism(ctx, manifest, events)
	if err != nil {
		return ValidationReport{}, err
	}
	scenarios = append(scenarios, sc1)

	// Scenario 2: Pause/resume across checkpoint does not skip or duplicate any item.
	sc2, err := verifyPauseResume(ctx, manifest, events, baseRes, baseIDs)
	if err != nil {
		return ValidationReport{}, err
	}
	scenarios = append(scenarios, sc2)

	// Scenario 3: Equal-timestamp ties remain strictly stable under adversarial input permutations.
	sc3, err := verifyTieBreakStability(ctx, manifest, events, baseRes.Metrics.StreamSHA256)
	if err != nil {
		return ValidationReport{}, err
	}
	scenarios = append(scenarios, sc3)

	// Scenario 4: Gap markers (recorded, sequence gap, time gap, and fault disconnect) propagate.
	sc4, err := verifyGapPropagation(ctx, manifest, events, faultPlanPath)
	if err != nil {
		return ValidationReport{}, err
	}
	scenarios = append(scenarios, sc4)

	// Scenario 5: Event-time vs receive-time axis + speed control with injected VirtualClock.
	sc5, err := verifyClockAndAxes(ctx, manifest, events)
	if err != nil {
		return ValidationReport{}, err
	}
	scenarios = append(scenarios, sc5)

	// Scenario 6: Fail-closed enforcement on private captures & unsupported external capabilities.
	sc6 := verifyFailClosedContracts()
	scenarios = append(scenarios, sc6)

	// Scenario 7: Tampered segment integrity failure detection.
	sc7, err := verifyTamperDetection(events)
	if err != nil {
		return ValidationReport{}, err
	}
	scenarios = append(scenarios, sc7)

	// M5 Throughput benchmarks on synthetic workload (JSONL vs binary TREC).
	benchmarks, crossMatch, err := runBenchmarks(ctx, benchEvents, benchSeed)
	if err != nil {
		return ValidationReport{}, err
	}

	allPass := crossMatch
	for _, s := range scenarios {
		if !s.Passed {
			allPass = false
		}
	}

	rep := ValidationReport{
		SchemaVersion:   domain.SchemaReportV1,
		GeneratedAt:     time.Now().UTC(),
		ExecutionMode:   domain.ModeFixture,
		SyntheticOnly:   true,
		BrokerLiveTests: "unverified (offline synthetic fixture mode only; no broker API or account accessed)",
		Environment: map[string]string{
			"go_version": runtime.Version(),
			"goos":       runtime.GOOS,
			"goarch":     runtime.GOARCH,
			"num_cpu":    fmt.Sprintf("%d", runtime.NumCPU()),
		},
		Workload: map[string]any{
			"fixture_manifest_id": manifest.ManifestID,
			"fixture_events":      manifest.TotalEvents,
			"benchmark_events":    benchEvents,
			"benchmark_seed":      benchSeed,
			"effective_date_ist":  manifest.EffectiveDate,
			"currency_unit":       "INR paise (int64)",
		},
		Scenarios:          scenarios,
		Benchmarks:         benchmarks,
		CrossFormatMatch:   crossMatch,
		Capabilities:       adapters.CapabilityMatrix(),
		AllScenariosPassed: allPass,
		Assumptions: []string{
			"All committed fixtures and benchmark ticks are 100% synthetic (data_rights=synthetic, synthetic=true).",
			"Monetary values are stored as exact int64 INR paise; optional fields remain null rather than coerced to zero.",
			"Persisted timestamps use UTC; Indian exchange session boundaries and effective dates use Asia/Kolkata (UTC+05:30).",
			"Parquet/Arrow, ClickHouse, and live broker capture adapters are explicitly unimplemented in the offline MVP and fail closed with UNSUPPORTED_CAPABILITY / PERMISSION_DENIED.",
			"Throughput figures are observed fixture baselines on the local machine above, not production SLA commitments.",
		},
	}
	return rep, nil
}

// WriteJSON writes ValidationReport atomically to path.
func WriteJSON(path string, rep ValidationReport) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	raw, err := json.MarshalIndent(rep, "", "  ")
	if err != nil {
		return err
	}
	raw = append(raw, '\n')
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, raw, 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func collectRun(ctx context.Context, m domain.ReplayManifest, evs []domain.RecordedEvent, cfg engine.Config) (engine.RunResult, []string, []domain.DeliveredItem, error) {
	var ids []string
	var items []domain.DeliveredItem
	res, err := engine.Replay(ctx, m, evs, cfg, engine.ConsumerFunc(func(_ context.Context, item domain.DeliveredItem) error {
		items = append(items, item)
		if item.Event != nil {
			ids = append(ids, fmt.Sprintf("E:%d:%s", item.DeliverySeq, item.Event.ID))
		} else if item.Gap != nil {
			ids = append(ids, fmt.Sprintf("G:%d:%s:%s", item.DeliverySeq, item.Gap.Reason, item.Gap.GapID))
		}
		return nil
	}))
	return res, ids, items, err
}

func verifyDeterminism(ctx context.Context, m domain.ReplayManifest, evs []domain.RecordedEvent) (ScenarioOutcome, engine.RunResult, []string, error) {
	cfg := engine.Config{
		RunID:            "det_check",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
	}
	res1, ids1, _, err := collectRun(ctx, m, evs, cfg)
	if err != nil {
		return ScenarioOutcome{}, engine.RunResult{}, nil, err
	}
	res2, ids2, _, err := collectRun(ctx, m, evs, cfg)
	if err != nil {
		return ScenarioOutcome{}, engine.RunResult{}, nil, err
	}
	res3, ids3, _, err := collectRun(ctx, m, evs, cfg)
	if err != nil {
		return ScenarioOutcome{}, engine.RunResult{}, nil, err
	}
	sameHash := res1.Metrics.StreamSHA256 == res2.Metrics.StreamSHA256 && res2.Metrics.StreamSHA256 == res3.Metrics.StreamSHA256
	sameSeq := slicesEqual(ids1, ids2) && slicesEqual(ids2, ids3)
	return ScenarioOutcome{
		Name:   "same_manifest_produces_same_event_sequence_and_hash",
		Passed: sameHash && sameSeq && res1.Metrics.EventsDelivered > 0,
		Details: map[string]string{
			"runs":               "3",
			"stream_sha256":      res1.Metrics.StreamSHA256,
			"events_delivered":   fmt.Sprintf("%d", res1.Metrics.EventsDelivered),
			"gaps_emitted":       fmt.Sprintf("%d", res1.Metrics.GapsEmitted),
			"duplicates_skipped": fmt.Sprintf("%d", res1.Metrics.DuplicatesSkipped),
		},
	}, res1, ids1, nil
}

func verifyPauseResume(ctx context.Context, m domain.ReplayManifest, evs []domain.RecordedEvent, baseline engine.RunResult, baselineIDs []string) (ScenarioOutcome, error) {
	tmpDir, err := os.MkdirTemp("", "trec-resume-*")
	if err != nil {
		return ScenarioOutcome{}, err
	}
	defer os.RemoveAll(tmpDir)
	cpPath := filepath.Join(tmpDir, "cursor.json")

	// Pause after 13 source events (right in the middle of ties, sequence gap, and duplicate!).
	part1Cfg := engine.Config{
		RunID:            "resume_check",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
		PauseAfterSource: 13,
		CheckpointPath:   cpPath,
	}
	res1, ids1, _, err := collectRun(ctx, m, evs, part1Cfg)
	if err != nil {
		return ScenarioOutcome{}, err
	}

	loadedCursor, err := checkpoint.Load(cpPath, &m)
	if err != nil {
		return ScenarioOutcome{}, err
	}

	// Pause a second time after 12 more source events to test multi-hop resume!
	part2Cfg := engine.Config{
		RunID:            "resume_check",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
		PauseAfterSource: 12,
		CheckpointPath:   cpPath,
		ResumeCursor:     &loadedCursor,
	}
	res2, ids2, _, err := collectRun(ctx, m, evs, part2Cfg)
	if err != nil {
		return ScenarioOutcome{}, err
	}
	loadedCursor2, err := checkpoint.Load(cpPath, &m)
	if err != nil {
		return ScenarioOutcome{}, err
	}

	part3Cfg := engine.Config{
		RunID:            "resume_check",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
		CheckpointPath:   cpPath,
		ResumeCursor:     &loadedCursor2,
	}
	res3, ids3, _, err := collectRun(ctx, m, evs, part3Cfg)
	if err != nil {
		return ScenarioOutcome{}, err
	}

	combined := make([]string, 0, len(ids1)+len(ids2)+len(ids3))
	combined = append(combined, ids1...)
	combined = append(combined, ids2...)
	combined = append(combined, ids3...)

	passed := res1.Metrics.Paused &&
		res2.Metrics.Paused &&
		res3.Metrics.Completed &&
		res3.Metrics.StreamSHA256 == baseline.Metrics.StreamSHA256 &&
		res3.Metrics.EventsDelivered == baseline.Metrics.EventsDelivered &&
		res3.Metrics.GapsEmitted == baseline.Metrics.GapsEmitted &&
		res3.Metrics.DuplicatesSkipped == baseline.Metrics.DuplicatesSkipped &&
		slicesEqual(combined, baselineIDs)

	return ScenarioOutcome{
		Name:   "pause_resume_does_not_skip_or_duplicate",
		Passed: passed,
		Details: map[string]string{
			"hops":             "3 (2 pauses + completion)",
			"baseline_sha256":  baseline.Metrics.StreamSHA256,
			"resumed_sha256":   res3.Metrics.StreamSHA256,
			"baseline_items":   fmt.Sprintf("%d", len(baselineIDs)),
			"combined_items":   fmt.Sprintf("%d", len(combined)),
			"cursor_sha256_p1": loadedCursor.CursorSHA256,
		},
	}, nil
}

func verifyTieBreakStability(ctx context.Context, m domain.ReplayManifest, evs []domain.RecordedEvent, baselineHash string) (ScenarioOutcome, error) {
	shuffled := make([]domain.RecordedEvent, len(evs))
	copy(shuffled, evs)
	rng := rand.New(rand.NewPCG(999111, 222333))
	rng.Shuffle(len(shuffled), func(i, j int) { shuffled[i], shuffled[j] = shuffled[j], shuffled[i] })

	cfg := engine.Config{
		RunID:            "tie_break_check",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
	}
	res, _, _, err := collectRun(ctx, m, shuffled, cfg)
	if err != nil {
		return ScenarioOutcome{}, err
	}
	passed := res.Metrics.StreamSHA256 == baselineHash
	return ScenarioOutcome{
		Name:   "equal_timestamp_ties_stable",
		Passed: passed,
		Details: map[string]string{
			"baseline_sha256": baselineHash,
			"shuffled_sha256": res.Metrics.StreamSHA256,
		},
	}, nil
}

func verifyGapPropagation(ctx context.Context, m domain.ReplayManifest, evs []domain.RecordedEvent, faultPlanPath string) (ScenarioOutcome, error) {
	var fp *fault.Plan
	if faultPlanPath != "" {
		p, err := fault.LoadPlan(faultPlanPath)
		if err != nil {
			return ScenarioOutcome{}, err
		}
		fp = &p
	}
	cfg := engine.Config{
		RunID:            "gap_propagation_check",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
		FaultPlan:        fp,
	}
	res, _, items, err := collectRun(ctx, m, evs, cfg)
	if err != nil {
		return ScenarioOutcome{}, err
	}
	reasons := map[domain.GapReason]int{}
	for _, it := range items {
		if it.Gap != nil {
			reasons[it.Gap.Reason]++
		}
	}
	passed := reasons[domain.GapReasonSequenceGap] > 0 &&
		reasons[domain.GapReasonTimeGap] > 0 &&
		reasons[domain.GapReasonSourceDisconnect] > 0
	return ScenarioOutcome{
		Name:   "gap_markers_propagate",
		Passed: passed,
		Details: map[string]string{
			"total_gaps":      fmt.Sprintf("%d", res.Metrics.GapsEmitted),
			"sequence_gaps":   fmt.Sprintf("%d", reasons[domain.GapReasonSequenceGap]),
			"time_gaps":       fmt.Sprintf("%d", reasons[domain.GapReasonTimeGap]),
			"disconnect_gaps": fmt.Sprintf("%d", reasons[domain.GapReasonSourceDisconnect]),
			"fault_drop_gaps": fmt.Sprintf("%d", reasons[domain.GapReasonFaultInjectedDrop]),
			"faults_injected": fmt.Sprintf("%d", res.Metrics.FaultsInjected),
		},
	}, nil
}

func verifyClockAndAxes(ctx context.Context, m domain.ReplayManifest, evs []domain.RecordedEvent) (ScenarioOutcome, error) {
	vc1x := clock.NewVirtualClock(time.Time{})
	res1x, _, _, err := collectRun(ctx, m, evs, engine.Config{
		RunID:       "clock_1x",
		Mode:        domain.ModeFixture,
		Axis:        domain.AxisEventTime,
		SpeedFactor: 1.0,
		Clock:       vc1x,
	})
	if err != nil {
		return ScenarioOutcome{}, err
	}
	vc10x := clock.NewVirtualClock(time.Time{})
	res10x, _, _, err := collectRun(ctx, m, evs, engine.Config{
		RunID:       "clock_10x",
		Mode:        domain.ModeFixture,
		Axis:        domain.AxisEventTime,
		SpeedFactor: 10.0,
		Clock:       vc10x,
	})
	if err != nil {
		return ScenarioOutcome{}, err
	}
	vcRecv := clock.NewVirtualClock(time.Time{})
	resRecv, _, _, err := collectRun(ctx, m, evs, engine.Config{
		RunID:       "axis_receive",
		Mode:        domain.ModeFixture,
		Axis:        domain.AxisReceiveTime,
		SpeedFactor: 1.0,
		Clock:       vcRecv,
	})
	if err != nil {
		return ScenarioOutcome{}, err
	}
	// 1x virtual sleep should be roughly 10x larger than 10x speed, and stream hash is invariant across speed!
	speedOK := res1x.Metrics.VirtualElapsedMS > 0 &&
		res10x.Metrics.VirtualElapsedMS > 0 &&
		res1x.Metrics.VirtualElapsedMS > res10x.Metrics.VirtualElapsedMS*8 &&
		res1x.Metrics.StreamSHA256 == res10x.Metrics.StreamSHA256 &&
		resRecv.Metrics.Completed

	return ScenarioOutcome{
		Name:   "event_and_arrival_axes_with_injected_virtual_clock",
		Passed: speedOK,
		Details: map[string]string{
			"virtual_elapsed_1x_ms":   fmt.Sprintf("%d", res1x.Metrics.VirtualElapsedMS),
			"virtual_elapsed_10x_ms":  fmt.Sprintf("%d", res10x.Metrics.VirtualElapsedMS),
			"receive_axis_elapsed_ms": fmt.Sprintf("%d", resRecv.Metrics.VirtualElapsedMS),
			"hash_invariant_speed":    fmt.Sprintf("%t", res1x.Metrics.StreamSHA256 == res10x.Metrics.StreamSHA256),
		},
	}, nil
}

func verifyFailClosedContracts() ScenarioOutcome {
	// Private capture in fixture mode must be rejected.
	privErr := domain.ValidateProvenance(domain.Provenance{
		DataRights: domain.RightsLicensedPrivate,
		Synthetic:  false,
		CaptureID:  "priv_test",
	}, domain.ModeFixture, false)

	// Parquet export must fail closed with UNSUPPORTED_CAPABILITY.
	parqErr := adapters.ValidateExternalAdapter(adapters.ExternalAdapterConfig{
		Mode:           domain.ModeFixture,
		AdapterName:    "parquet_arrow_export",
		Timeout:        5 * time.Second,
		MaxReadRetries: 1,
	})

	// Write request must be rejected with PERMISSION_DENIED.
	writeErr := adapters.ValidateExternalAdapter(adapters.ExternalAdapterConfig{
		Mode:           domain.ModeSandbox,
		AdapterName:    "broker_live_capture",
		EndpointHost:   "api.upstox.com",
		Timeout:        5 * time.Second,
		MaxReadRetries: 1,
		WriteRequested: true,
	})

	// Non-allowlisted host must fail closed with PERMISSION_DENIED.
	hostErr := adapters.ValidateExternalAdapter(adapters.ExternalAdapterConfig{
		Mode:           domain.ModeLiveReadOnly,
		AdapterName:    "broker_live_capture",
		EndpointHost:   "untrusted.example.com",
		Timeout:        5 * time.Second,
		MaxReadRetries: 1,
	})

	passed := domain.CodeOf(privErr) == domain.ErrPrivateCaptureRejected &&
		domain.CodeOf(parqErr) == domain.ErrUnsupportedCapability &&
		domain.CodeOf(writeErr) == domain.ErrPermissionDenied &&
		domain.CodeOf(hostErr) == domain.ErrPermissionDenied

	return ScenarioOutcome{
		Name:   "fail_closed_private_capture_and_capability_boundaries",
		Passed: passed,
		Details: map[string]string{
			"private_capture_code": string(domain.CodeOf(privErr)),
			"parquet_adapter_code": string(domain.CodeOf(parqErr)),
			"write_attempt_code":   string(domain.CodeOf(writeErr)),
			"host_allowlist_code":  string(domain.CodeOf(hostErr)),
		},
	}
}

func verifyTamperDetection(events []domain.RecordedEvent) (ScenarioOutcome, error) {
	tmpDir, err := os.MkdirTemp("", "trec-tamper-*")
	if err != nil {
		return ScenarioOutcome{}, err
	}
	defer os.RemoveAll(tmpDir)

	segPath := filepath.Join(tmpDir, "seg-001.jsonl")
	ref, _, err := storage.WriteJSONLSegment(segPath, "seg-001", events[:5], storage.SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		return ScenarioOutcome{}, err
	}
	raw, err := os.ReadFile(segPath)
	if err != nil {
		return ScenarioOutcome{}, err
	}
	// Flip one byte inside the recorded segment.
	raw[len(raw)/2] ^= 0x01
	if err := os.WriteFile(segPath, raw, 0o644); err != nil {
		return ScenarioOutcome{}, err
	}
	_, _, readErr := storage.ReadJSONLSegment(segPath, &ref, false)
	code := domain.CodeOf(readErr)
	passed := readErr != nil && (code == domain.ErrChecksumMismatch || code == domain.ErrInvalidInput)
	return ScenarioOutcome{
		Name:   "tampered_segment_rejected",
		Passed: passed,
		Details: map[string]string{
			"detected_error_code": string(code),
		},
	}, nil
}

func runBenchmarks(ctx context.Context, count int, seed int64) ([]FormatBenchmark, bool, error) {
	tmpDir, err := os.MkdirTemp("", "trec-bench-*")
	if err != nil {
		return nil, false, err
	}
	defer os.RemoveAll(tmpDir)

	rawEvents := synth.GenerateEvents(synth.GeneratorOptions{
		Seed:           seed,
		Count:          count,
		EffectiveDate:  "2026-11-27",
		CaptureID:      fmt.Sprintf("bench_seed_%d", seed),
		IncludeEdgeOps: false,
	})

	prov := rawEvents[0].Provenance
	createdAt := time.Date(2026, 11, 27, 10, 5, 0, 0, time.UTC)

	// 1. JSONL format benchmark.
	jsonlPath := filepath.Join(tmpDir, "bench.jsonl")
	t0 := time.Now()
	jRef, jSealed, err := storage.WriteJSONLSegment(jsonlPath, "bench-jsonl", rawEvents, storage.SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		return nil, false, err
	}
	jWriteMS := float64(time.Since(t0).Microseconds()) / 1000.0

	jManifest, err := storage.BuildManifest("bench_jsonl", "rec_bench", "2026-11-27", domain.ModeFixture, prov, domain.SchemaJSONLFormat, createdAt, []domain.SegmentRef{jRef}, jSealed, false)
	if err != nil {
		return nil, false, err
	}

	t1 := time.Now()
	jLoaded, _, err := storage.ReadJSONLSegment(jsonlPath, &jRef, false)
	if err != nil {
		return nil, false, err
	}
	jReadMS := float64(time.Since(t1).Microseconds()) / 1000.0

	t2 := time.Now()
	jRes, err := engine.Replay(ctx, jManifest, jLoaded, engine.Config{
		RunID:       "bench_jsonl",
		Mode:        domain.ModeFixture,
		Axis:        domain.AxisEventTime,
		SpeedFactor: 0,
	}, engine.ConsumerFunc(func(_ context.Context, _ domain.DeliveredItem) error { return nil }))
	if err != nil {
		return nil, false, err
	}
	jReplayDur := time.Since(t2)
	jReplayMS := float64(jReplayDur.Microseconds()) / 1000.0

	// 2. Compact binary TREC format benchmark.
	binPath := filepath.Join(tmpDir, "bench.trec")
	b0 := time.Now()
	bRef, bSealed, err := storage.WriteBinarySegment(binPath, "bench-bin", rawEvents, storage.SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		return nil, false, err
	}
	bWriteMS := float64(time.Since(b0).Microseconds()) / 1000.0

	bManifest, err := storage.BuildManifest("bench_bin", "rec_bench", "2026-11-27", domain.ModeFixture, prov, domain.SchemaBinaryFormat, createdAt, []domain.SegmentRef{bRef}, bSealed, false)
	if err != nil {
		return nil, false, err
	}

	b1 := time.Now()
	bLoaded, _, err := storage.ReadBinarySegmentFast(binPath, &bRef, false)
	if err != nil {
		return nil, false, err
	}
	bReadMS := float64(time.Since(b1).Microseconds()) / 1000.0

	b2 := time.Now()
	bRes, err := engine.Replay(ctx, bManifest, bLoaded, engine.Config{
		RunID:       "bench_bin",
		Mode:        domain.ModeFixture,
		Axis:        domain.AxisEventTime,
		SpeedFactor: 0,
	}, engine.ConsumerFunc(func(_ context.Context, _ domain.DeliveredItem) error { return nil }))
	if err != nil {
		return nil, false, err
	}
	bReplayDur := time.Since(b2)
	bReplayMS := float64(bReplayDur.Microseconds()) / 1000.0

	jSec := jReplayDur.Seconds()
	if jSec <= 0 {
		jSec = 1e-6
	}
	bSec := bReplayDur.Seconds()
	if bSec <= 0 {
		bSec = 1e-6
	}

	benchmarks := []FormatBenchmark{
		{
			Format:               domain.SchemaJSONLFormat,
			EventCount:           count,
			SegmentBytes:         jRef.ByteSize,
			WriteDurationMS:      round2(jWriteMS),
			ReadVerifyDurationMS: round2(jReadMS),
			ReplayDurationMS:     round2(jReplayMS),
			ReplayEventsPerSec:   round2(float64(count) / jSec),
			ReplayMBPerSec:       round2((float64(jRef.ByteSize) / (1024 * 1024)) / jSec),
			StreamSHA256:         jRes.Metrics.StreamSHA256,
			SegmentSHA256:        jRef.SHA256,
		},
		{
			Format:               domain.SchemaBinaryFormat,
			EventCount:           count,
			SegmentBytes:         bRef.ByteSize,
			WriteDurationMS:      round2(bWriteMS),
			ReadVerifyDurationMS: round2(bReadMS),
			ReplayDurationMS:     round2(bReplayMS),
			ReplayEventsPerSec:   round2(float64(count) / bSec),
			ReplayMBPerSec:       round2((float64(bRef.ByteSize) / (1024 * 1024)) / bSec),
			StreamSHA256:         bRes.Metrics.StreamSHA256,
			SegmentSHA256:        bRef.SHA256,
		},
	}

	// Stream SHA-256 MUST match identically across JSONL and compact binary TREC!
	crossMatch := jRes.Metrics.StreamSHA256 == bRes.Metrics.StreamSHA256
	return benchmarks, crossMatch, nil
}

func round2(v float64) float64 {
	return float64(int64(v*100+0.5)) / 100
}

func slicesEqual(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}
