package storage

import (
	"os"
	"path/filepath"
	"testing"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
	"trading-india/tick-data-replay-engine/internal/synth"
)

func TestJSONLAndBinaryRoundTripEquivalence(t *testing.T) {
	tmp := t.TempDir()
	events := synth.GenerateEvents(synth.GeneratorOptions{
		Seed:           42,
		Count:          35,
		EffectiveDate:  "2026-11-27",
		CaptureID:      "test_roundtrip",
		IncludeEdgeOps: true,
	})

	jsonlPath := filepath.Join(tmp, "seg.jsonl")
	jRef, jSealed, err := WriteJSONLSegment(jsonlPath, "seg-jsonl", events, SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		t.Fatalf("WriteJSONLSegment: %v", err)
	}
	jRead, _, err := ReadJSONLSegment(jsonlPath, &jRef, false)
	if err != nil {
		t.Fatalf("ReadJSONLSegment: %v", err)
	}

	binPath := filepath.Join(tmp, "seg.trec")
	bRef, bSealed, err := WriteBinarySegment(binPath, "seg-bin", events, SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		t.Fatalf("WriteBinarySegment: %v", err)
	}
	bRead, _, err := ReadBinarySegment(binPath, &bRef, false)
	if err != nil {
		t.Fatalf("ReadBinarySegment: %v", err)
	}

	if len(jRead) != len(bRead) || len(jRead) != len(events) {
		t.Fatalf("event count mismatch: jsonl=%d bin=%d orig=%d", len(jRead), len(bRead), len(events))
	}
	for i := range jRead {
		if jRead[i].ID != bRead[i].ID || jRead[i].RecordHash != bRead[i].RecordHash {
			t.Fatalf("event %d mismatch across JSONL and TREC binary: %s vs %s", i, jRead[i].RecordHash, bRead[i].RecordHash)
		}
		if jSealed[i].RecordHash != bSealed[i].RecordHash {
			t.Fatalf("sealed hash mismatch at %d", i)
		}
		// Verify nil EventTS and nil SourceSeq survive lossless binary encoding.
		if (jRead[i].EventTS == nil) != (bRead[i].EventTS == nil) {
			t.Fatalf("EventTS nullability changed at %d", i)
		}
		if (jRead[i].SourceSeq == nil) != (bRead[i].SourceSeq == nil) {
			t.Fatalf("SourceSeq nullability changed at %d", i)
		}
	}
}

func TestTamperDetectionBothFormats(t *testing.T) {
	tmp := t.TempDir()
	events := synth.GenerateEvents(synth.GeneratorOptions{Seed: 7, Count: 10, EffectiveDate: "2026-11-27"})

	// JSONL tamper test.
	jp := filepath.Join(tmp, "tamper.jsonl")
	jRef, _, err := WriteJSONLSegment(jp, "j1", events, SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := os.ReadFile(jp)
	raw[len(raw)/2] ^= 0x04
	_ = os.WriteFile(jp, raw, 0o644)
	if _, _, err := ReadJSONLSegment(jp, &jRef, false); err == nil {
		t.Fatalf("expected error on tampered JSONL segment")
	}

	// Binary CRC32 tamper test.
	bp := filepath.Join(tmp, "tamper.trec")
	bRef, _, err := WriteBinarySegment(bp, "b1", events, SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		t.Fatal(err)
	}
	bRaw, _ := os.ReadFile(bp)
	bRaw[len(bRaw)-10] ^= 0xFF
	_ = os.WriteFile(bp, bRaw, 0o644)
	if _, _, err := ReadBinarySegment(bp, &bRef, false); domain.CodeOf(err) != domain.ErrChecksumMismatch {
		t.Fatalf("expected CHECKSUM_MISMATCH on tampered binary segment, got %v", err)
	}
}

func TestManifestPathTraversalRejected(t *testing.T) {
	tmp := t.TempDir()
	events := synth.GenerateEvents(synth.GeneratorOptions{Seed: 9, Count: 4, EffectiveDate: "2026-11-27"})
	jp := filepath.Join(tmp, "seg.jsonl")
	ref, sealed, err := WriteJSONLSegment(jp, "s1", events, SegmentWriterOptions{StartOrdinal: 1})
	if err != nil {
		t.Fatal(err)
	}
	ref.Path = "../escape.jsonl"
	m, err := BuildManifest("mf_bad", "rec_bad", "2026-11-27", domain.ModeFixture, sealed[0].Provenance, domain.SchemaJSONLFormat, time.Now().UTC(), []domain.SegmentRef{ref}, sealed, false)
	if err != nil {
		t.Fatal(err)
	}
	mp := filepath.Join(tmp, "manifest.json")
	if err := WriteManifest(mp, m, false); err != nil {
		t.Fatal(err)
	}
	if _, _, err := LoadAllSegments(mp, false); domain.CodeOf(err) != domain.ErrPermissionDenied {
		t.Fatalf("expected PERMISSION_DENIED for path traversal, got %v", err)
	}
}

func TestNonMonotonicOrdinalRejected(t *testing.T) {
	tmp := t.TempDir()
	events := synth.GenerateEvents(synth.GeneratorOptions{Seed: 3, Count: 5, EffectiveDate: "2026-11-27"})
	events[2].Ordinal = events[1].Ordinal // duplicate ordinal
	_, _, err := WriteJSONLSegment(filepath.Join(tmp, "bad.jsonl"), "s", events, SegmentWriterOptions{StartOrdinal: 0})
	if domain.CodeOf(err) != domain.ErrOrderViolation {
		t.Fatalf("expected ORDER_VIOLATION, got %v", err)
	}
}
