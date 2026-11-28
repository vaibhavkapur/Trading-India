package engine_test

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"math/rand/v2"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"trading-india/tick-data-replay-engine/internal/checkpoint"
	"trading-india/tick-data-replay-engine/internal/clock"
	"trading-india/tick-data-replay-engine/internal/domain"
	"trading-india/tick-data-replay-engine/internal/engine"
	"trading-india/tick-data-replay-engine/internal/fault"
	"trading-india/tick-data-replay-engine/internal/storage"
	"trading-india/tick-data-replay-engine/internal/synth"
)

func loadFixtureBundle(t *testing.T) (domain.ReplayManifest, []domain.RecordedEvent) {
	t.Helper()
	mp := filepath.Join("..", "..", "fixtures", "v1", "manifest.json")
	m, evs, err := storage.LoadAllSegments(mp, false)
	if err != nil {
		t.Fatalf("LoadAllSegments(%s): %v", mp, err)
	}
	return m, evs
}

func collectAll(t *testing.T, m domain.ReplayManifest, evs []domain.RecordedEvent, cfg engine.Config) (engine.RunResult, []domain.DeliveredItem) {
	t.Helper()
	var items []domain.DeliveredItem
	res, err := engine.Replay(context.Background(), m, evs, cfg, engine.ConsumerFunc(func(_ context.Context, it domain.DeliveredItem) error {
		items = append(items, it)
		return nil
	}))
	if err != nil {
		t.Fatalf("Replay failed: %v", err)
	}
	return res, items
}

// Required Scenario 1: Same manifest produces same event sequence and hash.
func TestScenarioSameManifestDeterministicSequenceAndHash(t *testing.T) {
	m, evs := loadFixtureBundle(t)
	cfg := engine.Config{
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
	}
	res1, items1 := collectAll(t, m, evs, cfg)
	res2, items2 := collectAll(t, m, evs, cfg)

	if res1.Metrics.StreamSHA256 != res2.Metrics.StreamSHA256 {
		t.Fatalf("stream SHA-256 diverged across identical runs: %s vs %s", res1.Metrics.StreamSHA256, res2.Metrics.StreamSHA256)
	}
	if len(items1) != len(items2) || len(items1) == 0 {
		t.Fatalf("delivered item count diverged: %d vs %d", len(items1), len(items2))
	}
	for i := range items1 {
		if items1[i].DeliverySeq != items2[i].DeliverySeq {
			t.Fatalf("delivery seq mismatch at %d", i)
		}
		if (items1[i].Event != nil) != (items2[i].Event != nil) {
			t.Fatalf("item kind mismatch at %d", i)
		}
		if items1[i].Event != nil && items1[i].Event.ID != items2[i].Event.ID {
			t.Fatalf("event ID mismatch at %d: %s vs %s", i, items1[i].Event.ID, items2[i].Event.ID)
		}
		if items1[i].Gap != nil && items1[i].Gap.GapID != items2[i].Gap.GapID {
			t.Fatalf("gap ID mismatch at %d: %s vs %s", i, items1[i].Gap.GapID, items2[i].Gap.GapID)
		}
	}

	// Also prove JSONL manifest and binary TREC manifest produce the EXACT same stream SHA-256.
	binM, binEvs, err := storage.LoadAllSegments(filepath.Join("..", "..", "fixtures", "v1", "manifest-bin.json"), false)
	if err != nil {
		t.Fatalf("LoadAllSegments binary: %v", err)
	}
	resBin, _ := collectAll(t, binM, binEvs, cfg)
	if resBin.Metrics.StreamSHA256 != res1.Metrics.StreamSHA256 {
		t.Fatalf("binary TREC stream hash %s != JSONL stream hash %s", resBin.Metrics.StreamSHA256, res1.Metrics.StreamSHA256)
	}
}

// Required Scenario 2: Pause/resume does not skip or duplicate any item.
func TestScenarioPauseResumeZeroSkipZeroDuplicate(t *testing.T) {
	m, evs := loadFixtureBundle(t)
	baseRes, baseItems := collectAll(t, m, evs, engine.Config{
		RunID:            "baseline",
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      2.0,
		TimeGapThreshold: 5 * time.Second,
	})

	cpPath := filepath.Join(t.TempDir(), "cursor.json")
	var combined []domain.DeliveredItem
	var cursor *domain.ReplayCursor

	// Pause at 4 distinct points (every 11 source events) to stress boundaries around ties, duplicates, and gaps.
	for hop := 0; hop < 10; hop++ {
		res, err := engine.Replay(context.Background(), m, evs, engine.Config{
			RunID:            "resumable",
			Mode:             domain.ModeFixture,
			Axis:             domain.AxisEventTime,
			SpeedFactor:      2.0,
			TimeGapThreshold: 5 * time.Second,
			PauseAfterSource: 11,
			CheckpointPath:   cpPath,
			ResumeCursor:     cursor,
		}, engine.ConsumerFunc(func(_ context.Context, it domain.DeliveredItem) error {
			combined = append(combined, it)
			return nil
		}))
		if err != nil {
			t.Fatalf("hop %d failed: %v", hop, err)
		}
		if res.Metrics.Completed {
			if res.Metrics.StreamSHA256 != baseRes.Metrics.StreamSHA256 {
				t.Fatalf("resumed stream SHA-256 %s != baseline %s", res.Metrics.StreamSHA256, baseRes.Metrics.StreamSHA256)
			}
			if res.Metrics.EventsDelivered != baseRes.Metrics.EventsDelivered ||
				res.Metrics.GapsEmitted != baseRes.Metrics.GapsEmitted ||
				res.Metrics.DuplicatesSkipped != baseRes.Metrics.DuplicatesSkipped {
				t.Fatalf("resumed counters mismatch: got %+v vs base %+v", res.Metrics, baseRes.Metrics)
			}
			break
		}
		loaded, err := checkpoint.Load(cpPath, &m)
		if err != nil {
			t.Fatalf("checkpoint.Load hop %d: %v", hop, err)
		}
		cursor = &loaded
	}

	if len(combined) != len(baseItems) {
		t.Fatalf("combined delivered items %d != baseline %d", len(combined), len(baseItems))
	}
	for i := range baseItems {
		if combined[i].DeliverySeq != baseItems[i].DeliverySeq {
			t.Fatalf("delivery seq mismatch at %d: %d vs %d", i, combined[i].DeliverySeq, baseItems[i].DeliverySeq)
		}
		if baseItems[i].Event != nil && combined[i].Event.ID != baseItems[i].Event.ID {
			t.Fatalf("event ID mismatch at %d", i)
		}
		if baseItems[i].Gap != nil && combined[i].Gap.GapID != baseItems[i].Gap.GapID {
			t.Fatalf("gap ID mismatch at %d", i)
		}
	}

	// Tampered checkpoint must fail closed with CORRUPT_CHECKPOINT.
	raw, _ := os.ReadFile(cpPath)
	raw[len(raw)/2] ^= 0x01
	_ = os.WriteFile(cpPath, raw, 0o644)
	if _, err := checkpoint.Load(cpPath, &m); domain.CodeOf(err) != domain.ErrCorruptCheckpoint {
		t.Fatalf("expected CORRUPT_CHECKPOINT on tampered cursor, got %v", err)
	}
}

// Required Scenario 3: Equal timestamp ties are strictly stable across arbitrary permutations.
func TestScenarioEqualTimestampTiesStable(t *testing.T) {
	ts := time.Date(2026, 11, 27, 4, 0, 0, 0, time.UTC)
	prov := domain.Provenance{DataRights: domain.RightsSynthetic, Synthetic: true, CaptureID: "tie_test"}
	makeEv := func(ord uint64, src, inst string, seq *uint64) domain.RecordedEvent {
		ev, err := domain.SealEvent(domain.RecordedEvent{
			SchemaVersion: domain.SchemaEventV1,
			Ordinal:       ord,
			EventTS:       domain.PtrTime(ts),
			ReceiveTS:     ts.Add(5 * time.Millisecond),
			IngestTS:      ts.Add(6 * time.Millisecond),
			SourceSeq:     seq,
			Source:        src,
			Instrument:    inst,
			EffectiveDate: "2026-11-27",
			ExecutionMode: domain.ModeFixture,
			Kind:          domain.KindQuote,
			Provenance:    prov,
			Payload: &domain.MarketPayload{
				Currency:  "INR",
				PriceUnit: "paise",
				QtyUnit:   "shares",
				LastPaise: domain.PtrInt64(100000 + int64(ord)*5),
			},
		}, domain.GenesisHash)
		if err != nil {
			t.Fatal(err)
		}
		return ev
	}

	// All 6 events share identical EventTS and identical ReceiveTS!
	canonical := []domain.RecordedEvent{
		makeEv(1, "dhan", "BSE:CASH:SYNTHREL", domain.PtrUint64(50)),
		makeEv(2, "groww", "NSE:CASH:SYNTHHDFC", nil),
		makeEv(3, "upstox", "NSE:CASH:SYNTHTCS", domain.PtrUint64(10)),
		makeEv(4, "zerodha", "NSE:CASH:SYNTHREL", domain.PtrUint64(10)),
		makeEv(5, "zerodha", "NSE:CASH:SYNTHREL", domain.PtrUint64(11)),
		makeEv(6, "zerodha", "NSE:CASH:SYNTHREL", nil),
	}

	ref, _, err := storage.WriteJSONLSegment(filepath.Join(t.TempDir(), "ties.jsonl"), "ties", canonical, storage.SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		t.Fatal(err)
	}
	m, err := storage.BuildManifest("mf_ties", "rec_ties", "2026-11-27", domain.ModeFixture, prov, domain.SchemaJSONLFormat, ts, []domain.SegmentRef{ref}, canonical, false)
	if err != nil {
		t.Fatal(err)
	}

	baseRes, baseItems := collectAll(t, m, canonical, engine.Config{Mode: domain.ModeFixture, Axis: domain.AxisEventTime})

	rng := rand.New(rand.NewPCG(12345, 67890))
	for trial := 0; trial < 20; trial++ {
		perm := make([]domain.RecordedEvent, len(canonical))
		copy(perm, canonical)
		rng.Shuffle(len(perm), func(i, j int) { perm[i], perm[j] = perm[j], perm[i] })

		res, items := collectAll(t, m, perm, engine.Config{Mode: domain.ModeFixture, Axis: domain.AxisEventTime})
		if res.Metrics.StreamSHA256 != baseRes.Metrics.StreamSHA256 {
			t.Fatalf("trial %d tie-break hash diverged: %s vs %s", trial, res.Metrics.StreamSHA256, baseRes.Metrics.StreamSHA256)
		}
		for i := range items {
			if items[i].Event.ID != baseItems[i].Event.ID {
				t.Fatalf("trial %d order diverged at pos %d", trial, i)
			}
		}
	}
}

// Required Scenario 4: Gap markers propagate (recorded, sequence gap, time gap, and fault-injected gaps).
func TestScenarioGapMarkersPropagate(t *testing.T) {
	m, evs := loadFixtureBundle(t)
	fp, err := fault.LoadPlan(filepath.Join("..", "..", "fixtures", "v1", "fault-plan.json"))
	if err != nil {
		t.Fatalf("LoadPlan: %v", err)
	}

	res, items := collectAll(t, m, evs, engine.Config{
		Mode:             domain.ModeFixture,
		Axis:             domain.AxisEventTime,
		SpeedFactor:      0,
		TimeGapThreshold: 5 * time.Second,
		FaultPlan:        &fp,
	})

	reasons := map[domain.GapReason]int{}
	for _, it := range items {
		if it.Gap != nil {
			reasons[it.Gap.Reason]++
		}
	}

	for _, want := range []domain.GapReason{
		domain.GapReasonSequenceGap,
		domain.GapReasonTimeGap,
		domain.GapReasonSourceDisconnect,
		domain.GapReasonFaultInjectedDrop,
	} {
		if reasons[want] == 0 {
			t.Fatalf("expected gap reason %q to propagate, got counts: %+v", want, reasons)
		}
	}
	if res.Metrics.DuplicatesSkipped == 0 {
		t.Fatalf("expected synthetic fixture duplicate to be skipped")
	}
	if res.Metrics.FaultsInjected != uint64(len(fp.Rules)) {
		t.Fatalf("expected %d injected faults, got %d", len(fp.Rules), res.Metrics.FaultsInjected)
	}
}

// Required Scenario 5: No private captures committed under fixtures/.
func TestNoPrivateCapturesCommitted(t *testing.T) {
	fixturesRoot := filepath.Join("..", "..", "fixtures")
	checkedManifests := 0
	err := filepath.WalkDir(fixturesRoot, func(path string, d os.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			if strings.Contains(strings.ToLower(d.Name()), "private") {
				return fmt.Errorf("private directory committed: %s", path)
			}
			return nil
		}
		lower := strings.ToLower(d.Name())
		if strings.Contains(lower, "private") || strings.HasSuffix(lower, ".parquet") || strings.HasSuffix(lower, ".pcap") {
			return fmt.Errorf("private or unsupported raw capture committed: %s", path)
		}
		if strings.HasPrefix(d.Name(), "manifest") && strings.HasSuffix(d.Name(), ".json") {
			checkedManifests++
			m, err := storage.LoadManifest(path, false)
			if err != nil {
				return fmt.Errorf("manifest %s failed synthetic-only validation: %w", path, err)
			}
			if !m.Provenance.Synthetic || m.Provenance.DataRights != domain.RightsSynthetic {
				return fmt.Errorf("non-synthetic manifest committed: %s", path)
			}
		}
		if strings.HasSuffix(d.Name(), ".jsonl") {
			raw, err := os.ReadFile(path)
			if err != nil {
				return err
			}
			for _, line := range strings.Split(strings.TrimSpace(string(raw)), "\n") {
				if line == "" {
					continue
				}
				var ev domain.RecordedEvent
				if err := json.Unmarshal([]byte(line), &ev); err != nil {
					return err
				}
				if !ev.Provenance.Synthetic || ev.Provenance.DataRights != domain.RightsSynthetic {
					return fmt.Errorf("non-synthetic event committed in %s", path)
				}
			}
		}
		return nil
	})
	if err != nil {
		t.Fatalf("private capture guard failed: %v", err)
	}
	if checkedManifests == 0 {
		t.Fatalf("expected at least one committed synthetic manifest")
	}
}

// Test speed control with VirtualClock and consumer error cancellation.
func TestClockSpeedControlAndConsumerErrorPropagation(t *testing.T) {
	m, evs := loadFixtureBundle(t)

	vc1 := clock.NewVirtualClock(time.Time{})
	res1, _ := collectAll(t, m, evs, engine.Config{
		Mode:        domain.ModeFixture,
		Axis:        domain.AxisEventTime,
		SpeedFactor: 1.0,
		Clock:       vc1,
	})
	vc5 := clock.NewVirtualClock(time.Time{})
	res5, _ := collectAll(t, m, evs, engine.Config{
		Mode:        domain.ModeFixture,
		Axis:        domain.AxisEventTime,
		SpeedFactor: 5.0,
		Clock:       vc5,
	})
	if res1.Metrics.VirtualElapsedMS <= res5.Metrics.VirtualElapsedMS*4 {
		t.Fatalf("expected 1x virtual elapsed (%dms) > 4x of 5x virtual elapsed (%dms)", res1.Metrics.VirtualElapsedMS, res5.Metrics.VirtualElapsedMS)
	}
	if res1.Metrics.StreamSHA256 != res5.Metrics.StreamSHA256 {
		t.Fatalf("speed factor altered stream SHA-256")
	}

	// Consumer error must terminate cleanly without deadlocking bounded queue.
	boom := errors.New("consumer_downstream_failure")
	_, err := engine.Replay(context.Background(), m, evs, engine.Config{
		Mode:          domain.ModeFixture,
		Axis:          domain.AxisReceiveTime,
		QueueCapacity: 2,
	}, engine.ConsumerFunc(func(_ context.Context, it domain.DeliveredItem) error {
		if it.DeliverySeq == 3 {
			return boom
		}
		return nil
	}))
	if !errors.Is(err, boom) {
		t.Fatalf("expected consumer error %v, got %v", boom, err)
	}
}

func BenchmarkReplaySynthetic10K(b *testing.B) {
	tmp := b.TempDir()
	raw := synth.GenerateEvents(synth.GeneratorOptions{
		Seed:          20261128,
		Count:         10000,
		EffectiveDate: "2026-11-27",
	})
	bp := filepath.Join(tmp, "bench.trec")
	ref, sealed, err := storage.WriteBinarySegment(bp, "b1", raw, storage.SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		b.Fatal(err)
	}
	m, err := storage.BuildManifest("mf_b", "rec_b", "2026-11-27", domain.ModeFixture, sealed[0].Provenance, domain.SchemaBinaryFormat, time.Now().UTC(), []domain.SegmentRef{ref}, sealed, false)
	if err != nil {
		b.Fatal(err)
	}
	loaded, _, err := storage.ReadBinarySegmentFast(bp, &ref, false)
	if err != nil {
		b.Fatal(err)
	}
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_, err := engine.Replay(context.Background(), m, loaded, engine.Config{
			Mode:        domain.ModeFixture,
			Axis:        domain.AxisEventTime,
			SpeedFactor: 0,
		}, engine.ConsumerFunc(func(_ context.Context, _ domain.DeliveredItem) error { return nil }))
		if err != nil {
			b.Fatal(err)
		}
	}
}
