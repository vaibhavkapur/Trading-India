// Command replay provides the CLI for the Indian Tick Data Replay Engine.
package main

import (
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"time"

	"trading-india/tick-data-replay-engine/internal/adapters"
	"trading-india/tick-data-replay-engine/internal/checkpoint"
	"trading-india/tick-data-replay-engine/internal/clock"
	"trading-india/tick-data-replay-engine/internal/domain"
	"trading-india/tick-data-replay-engine/internal/engine"
	"trading-india/tick-data-replay-engine/internal/fault"
	"trading-india/tick-data-replay-engine/internal/obs"
	"trading-india/tick-data-replay-engine/internal/report"
	"trading-india/tick-data-replay-engine/internal/storage"
	"trading-india/tick-data-replay-engine/internal/synth"
)

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(2)
	}
	sub := os.Args[1]
	args := os.Args[2:]

	var err error
	switch sub {
	case "gen-fixtures":
		err = cmdGenFixtures(args)
	case "verify":
		err = cmdVerify(args)
	case "run":
		err = cmdRun(args)
	case "demo":
		err = cmdDemo(args)
	case "report":
		err = cmdReport(args)
	case "health":
		err = cmdHealth(args)
	case "help", "-h", "--help":
		usage()
		return
	default:
		fmt.Fprintf(os.Stderr, "unknown subcommand %q\n", sub)
		usage()
		os.Exit(2)
	}
	if err != nil {
		fmt.Fprintf(os.Stderr, "error [%s]: %s\n", domain.CodeOf(err), domain.Redact(err.Error()))
		os.Exit(1)
	}
}

func usage() {
	fmt.Println(`Indian Tick Data Replay Engine (offline deterministic fixture CLI)

Subcommands:
  gen-fixtures  Generate deterministic synthetic Indian-market fixtures (JSONL + TREC binary + manifests)
  verify        Verify ReplayManifest, segment SHA-256 digests, hash chains, and data provenance
  run           Replay a manifest with configurable time axis, speed, clock, checkpoints, and fault plans
  demo          Run end-to-end local demo including pause/resume, fault injection, and failure scenario
  report        Execute verification suite + throughput benchmark and export machine-readable JSON report
  health        Print structured engine health, mode, and adapter capability status`)
}

func cmdGenFixtures(args []string) error {
	fs := flag.NewFlagSet("gen-fixtures", flag.ExitOnError)
	outDir := fs.String("out", "fixtures/v1", "output fixture directory")
	seed := fs.Int64("seed", 20261128, "deterministic PRNG seed")
	count := fs.Int("count", 40, "number of synthetic events to generate")
	date := fs.String("date", "2026-11-27", "IST effective trading date (YYYY-MM-DD)")
	if err := fs.Parse(args); err != nil {
		return err
	}

	events := synth.GenerateEvents(synth.GeneratorOptions{
		Seed:           *seed,
		Count:          *count,
		EffectiveDate:  *date,
		CaptureID:      "synth_nse_bse_20261127_v1",
		IncludeEdgeOps: true,
	})
	prov := events[0].Provenance
	createdAt := time.Date(2026, 11, 27, 10, 5, 0, 0, time.UTC)

	// Split across two segments to demonstrate multi-segment manifest verification.
	mid := len(events) / 2
	seg1Path := filepath.Join(*outDir, "segment-001.jsonl")
	seg2Path := filepath.Join(*outDir, "segment-002.jsonl")

	ref1, s1, err := storage.WriteJSONLSegment(seg1Path, "seg-001", events[:mid], storage.SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		return err
	}
	ref2, s2, err := storage.WriteJSONLSegment(seg2Path, "seg-002", events[mid:], storage.SegmentWriterOptions{
		StartOrdinal:    uint64(mid + 1),
		InitialPrevHash: ref1.ChainTailHash,
	})
	if err != nil {
		return err
	}
	allSealed := append(s1, s2...)
	manifest, err := storage.BuildManifest(
		"mf_synth_nse_bse_20261127_v1",
		"rec_synth_nse_bse_20261127",
		*date,
		domain.ModeFixture,
		prov,
		domain.SchemaJSONLFormat,
		createdAt,
		[]domain.SegmentRef{ref1, ref2},
		allSealed,
		false,
	)
	if err != nil {
		return err
	}
	if err := storage.WriteManifest(filepath.Join(*outDir, "manifest.json"), manifest, false); err != nil {
		return err
	}

	// Also emit a matching compact binary (.trec) segment & manifest for cross-format verification.
	binPath := filepath.Join(*outDir, "segment-all.trec")
	bRef, bSealed, err := storage.WriteBinarySegment(binPath, "seg-bin-001", events, storage.SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		return err
	}
	binManifest, err := storage.BuildManifest(
		"mf_synth_nse_bse_20261127_bin_v1",
		"rec_synth_nse_bse_20261127",
		*date,
		domain.ModeFixture,
		prov,
		domain.SchemaBinaryFormat,
		createdAt,
		[]domain.SegmentRef{bRef},
		bSealed,
		false,
	)
	if err != nil {
		return err
	}
	if err := storage.WriteManifest(filepath.Join(*outDir, "manifest-bin.json"), binManifest, false); err != nil {
		return err
	}

	fmt.Printf("Generated synthetic fixtures in %s (%d events, jsonl manifest_sha256=%s, bin manifest_sha256=%s)\n",
		*outDir, len(events), manifest.ManifestSHA256[:16], binManifest.ManifestSHA256[:16])
	return nil
}

func cmdVerify(args []string) error {
	fs := flag.NewFlagSet("verify", flag.ExitOnError)
	manifestPath := fs.String("manifest", "fixtures/v1/manifest.json", "path to ReplayManifest JSON")
	allowPrivate := fs.Bool("allow-private", false, "opt-in to verify explicitly licensed private captures")
	if err := fs.Parse(args); err != nil {
		return err
	}
	m, evs, err := storage.LoadAllSegments(*manifestPath, *allowPrivate)
	if err != nil {
		return err
	}
	out := map[string]any{
		"status":          "verified",
		"manifest_id":     m.ManifestID,
		"manifest_sha256": m.ManifestSHA256,
		"format":          m.Format,
		"data_rights":     m.Provenance.DataRights,
		"synthetic":       m.Provenance.Synthetic,
		"segments":        len(m.Segments),
		"total_events":    len(evs),
		"instruments":     m.Instruments,
		"sources":         m.Sources,
	}
	return printJSON(out)
}

func cmdRun(args []string) error {
	fs := flag.NewFlagSet("run", flag.ExitOnError)
	manifestPath := fs.String("manifest", "fixtures/v1/manifest.json", "path to ReplayManifest JSON")
	axis := fs.String("axis", string(domain.AxisEventTime), "time axis: event_ts or receive_ts")
	speed := fs.Float64("speed", 0, "replay speed factor (0=unthrottled, 1=1x, 10=10x)")
	clockMode := fs.String("clock", "virtual", "clock type: virtual or real")
	timeGapMS := fs.Int64("time-gap-ms", 5000, "time gap threshold in milliseconds")
	pauseAfter := fs.Uint64("pause-after", 0, "optional number of source events after which to pause and save cursor")
	checkpointPath := fs.String("checkpoint", "", "path to save ReplayCursor")
	resumePath := fs.String("resume", "", "path to existing ReplayCursor to resume from")
	faultPlanPath := fs.String("faults", "", "optional FaultPlan JSON path")
	allowPrivate := fs.Bool("allow-private", false, "opt-in for licensed private captures")
	if err := fs.Parse(args); err != nil {
		return err
	}

	m, evs, err := storage.LoadAllSegments(*manifestPath, *allowPrivate)
	if err != nil {
		return err
	}

	var resumeCursor *domain.ReplayCursor
	if *resumePath != "" {
		c, err := checkpoint.Load(*resumePath, &m)
		if err != nil {
			return err
		}
		resumeCursor = &c
	}

	var fp *fault.Plan
	if *faultPlanPath != "" {
		p, err := fault.LoadPlan(*faultPlanPath)
		if err != nil {
			return err
		}
		fp = &p
	}

	var clk clock.Clock
	switch *clockMode {
	case "virtual":
		clk = clock.NewVirtualClock(time.Time{})
	case "real":
		clk = clock.NewRealClock()
	default:
		return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("unsupported clock %q", *clockMode))
	}

	logger := obs.NewLogger(os.Stderr, obs.CorrelationID(m.ManifestID, m.Provenance.Seed, *axis), false)
	cfg := engine.Config{
		Mode:             domain.ModeFixture,
		Axis:             domain.TimeAxis(*axis),
		SpeedFactor:      *speed,
		TimeGapThreshold: time.Duration(*timeGapMS) * time.Millisecond,
		PauseAfterSource: *pauseAfter,
		CheckpointPath:   *checkpointPath,
		ResumeCursor:     resumeCursor,
		FaultPlan:        fp,
		Clock:            clk,
		Logger:           logger,
		AllowPrivate:     *allowPrivate,
	}

	res, err := engine.Replay(context.Background(), m, evs, cfg, engine.ConsumerFunc(func(_ context.Context, _ domain.DeliveredItem) error {
		return nil
	}))
	if err != nil {
		return err
	}
	return printJSON(res)
}

func cmdDemo(args []string) error {
	fs := flag.NewFlagSet("demo", flag.ExitOnError)
	manifestPath := fs.String("manifest", "fixtures/v1/manifest.json", "path to synthetic fixture manifest")
	faultPlanPath := fs.String("faults", "fixtures/v1/fault-plan.json", "path to synthetic fault plan")
	if err := fs.Parse(args); err != nil {
		return err
	}

	ctx := context.Background()
	m, evs, err := storage.LoadAllSegments(*manifestPath, false)
	if err != nil {
		return err
	}

	// 1. Deterministic baseline run on synthetic NSE/BSE fixtures.
	var delivered []domain.DeliveredItem
	baseRes, err := engine.Replay(ctx, m, evs, engine.Config{
		RunID:            "demo_baseline",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      10.0,
		TimeGapThreshold: 5 * time.Second,
		Clock:            clock.NewVirtualClock(time.Time{}),
	}, engine.ConsumerFunc(func(_ context.Context, it domain.DeliveredItem) error {
		delivered = append(delivered, it)
		return nil
	}))
	if err != nil {
		return err
	}

	// 2. Pause & Resume verification via atomic ReplayCursor.
	tmpDir, err := os.MkdirTemp("", "trec-demo-*")
	if err != nil {
		return err
	}
	defer os.RemoveAll(tmpDir)
	cpPath := filepath.Join(tmpDir, "demo-cursor.json")

	part1, err := engine.Replay(ctx, m, evs, engine.Config{
		RunID:            "demo_pause_resume",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      10.0,
		TimeGapThreshold: 5 * time.Second,
		PauseAfterSource: 15,
		CheckpointPath:   cpPath,
	}, engine.ConsumerFunc(func(_ context.Context, _ domain.DeliveredItem) error { return nil }))
	if err != nil {
		return err
	}
	loadedCursor, err := checkpoint.Load(cpPath, &m)
	if err != nil {
		return err
	}
	part2, err := engine.Replay(ctx, m, evs, engine.Config{
		RunID:            "demo_pause_resume",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      10.0,
		TimeGapThreshold: 5 * time.Second,
		CheckpointPath:   cpPath,
		ResumeCursor:     &loadedCursor,
	}, engine.ConsumerFunc(func(_ context.Context, _ domain.DeliveredItem) error { return nil }))
	if err != nil {
		return err
	}

	// 3. Fault-injected strategy resilience replay.
	fp, err := fault.LoadPlan(*faultPlanPath)
	if err != nil {
		return err
	}
	faultRes, err := engine.Replay(ctx, m, evs, engine.Config{
		RunID:            "demo_fault_injection",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
		FaultPlan:        &fp,
	}, engine.ConsumerFunc(func(_ context.Context, _ domain.DeliveredItem) error { return nil }))
	if err != nil {
		return err
	}

	// 4. Project-specific failure scenario: tampered fixture / unlicensed private capture fail closed.
	privErr := domain.ValidateProvenance(domain.Provenance{
		DataRights: domain.RightsLicensedPrivate,
		Synthetic:  false,
		CaptureID:  "unlicensed_private_dump",
	}, domain.ModeFixture, false)

	// Extract first 3 items as concrete fixture sample.
	sampleCount := 3
	if len(delivered) < sampleCount {
		sampleCount = len(delivered)
	}

	summary := map[string]any{
		"demo":                    "Indian Tick Data Replay Engine — Synthetic Offline Demo",
		"mode":                    domain.ModeFixture,
		"manifest_id":             m.ManifestID,
		"manifest_sha256":         m.ManifestSHA256,
		"effective_date_ist":      m.EffectiveDate,
		"baseline_metrics":        baseRes.Metrics,
		"pause_resume_verified":   part1.Metrics.Paused && part2.Metrics.Completed && part2.Metrics.StreamSHA256 == baseRes.Metrics.StreamSHA256,
		"pause_resume_stream_sha": part2.Metrics.StreamSHA256,
		"fault_injection_metrics": faultRes.Metrics,
		"sample_delivered_items":  delivered[:sampleCount],
		"failure_scenario": map[string]string{
			"scenario":   "reject_unlicensed_private_capture_in_fixture_mode",
			"error_code": string(domain.CodeOf(privErr)),
			"message":    privErr.Error(),
		},
	}
	return printJSON(summary)
}

func cmdReport(args []string) error {
	fs := flag.NewFlagSet("report", flag.ExitOnError)
	manifestPath := fs.String("manifest", "fixtures/v1/manifest.json", "path to fixture manifest")
	faultPlanPath := fs.String("faults", "fixtures/v1/fault-plan.json", "path to fault plan")
	outPath := fs.String("out", "out/validation-report.json", "output report JSON path")
	benchEvents := fs.Int("bench-events", 25000, "benchmark synthetic event count")
	benchSeed := fs.Int64("bench-seed", 20261128, "benchmark PRNG seed")
	if err := fs.Parse(args); err != nil {
		return err
	}
	rep, err := report.Generate(context.Background(), *manifestPath, *faultPlanPath, *benchEvents, *benchSeed)
	if err != nil {
		return err
	}
	if err := report.WriteJSON(*outPath, rep); err != nil {
		return err
	}
	if !rep.AllScenariosPassed {
		return domain.NewError(domain.ErrInvalidInput, "one or more validation report scenarios failed")
	}
	fmt.Printf("Wrote %s (all_scenarios_passed=%t, cross_format_match=%t)\n", *outPath, rep.AllScenariosPassed, rep.CrossFormatMatch)
	return nil
}

func cmdHealth(args []string) error {
	fs := flag.NewFlagSet("health", flag.ExitOnError)
	manifestPath := fs.String("manifest", "fixtures/v1/manifest.json", "optional manifest to verify")
	if err := fs.Parse(args); err != nil {
		return err
	}
	manifestStatus := "not_checked"
	manifestID := ""
	if *manifestPath != "" {
		if m, err := storage.LoadManifest(*manifestPath, false); err != nil {
			manifestStatus = fmt.Sprintf("unhealthy:%s", domain.CodeOf(err))
		} else {
			manifestStatus = "verified"
			manifestID = m.ManifestID
		}
	}
	out := map[string]any{
		"schema_version":  domain.SchemaHealthV1,
		"status":          "ok",
		"execution_mode":  domain.ModeFixture,
		"network_enabled": false,
		"manifest_status": manifestStatus,
		"manifest_id":     manifestID,
		"capabilities":    adapters.CapabilityMatrix(),
		"checked_at_utc":  time.Now().UTC(),
	}
	return printJSON(out)
}

func printJSON(v any) error {
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(v)
}
