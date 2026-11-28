// Package storage implements immutable recording segments (JSONL and compact binary TREC)
// and cryptographically verified ReplayManifest persistence.
package storage

import (
	"bufio"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
)

// SegmentWriterOptions controls segment writing and verification.
type SegmentWriterOptions struct {
	AllowPrivate    bool
	StartOrdinal    uint64 // If > 0, overrides ordinals starting here; if 0, expects events to already have monotonic ordinals >= 1.
	InitialPrevHash string // Optional previous hash for multi-segment continuity; defaults to domain.GenesisHash.
}

// WriteJSONLSegment validates, hash-chains, and atomically writes an immutable JSONL segment.
func WriteJSONLSegment(path, segmentID string, events []domain.RecordedEvent, opts SegmentWriterOptions) (domain.SegmentRef, []domain.RecordedEvent, error) {
	if len(events) == 0 {
		return domain.SegmentRef{}, nil, domain.NewError(domain.ErrInvalidInput, "cannot write empty segment")
	}
	sealed, err := prepareAndSealEvents(events, opts)
	if err != nil {
		return domain.SegmentRef{}, nil, err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to create segment directory", err)
	}
	tmpPath := path + ".tmp"
	f, err := os.OpenFile(tmpPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
	if err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to open temp segment file", err)
	}
	defer func() {
		_ = f.Close()
		_ = os.Remove(tmpPath)
	}()

	hasher := sha256.New()
	bw := bufio.NewWriterSize(io.MultiWriter(f, hasher), 64*1024)
	var written int64
	for _, ev := range sealed {
		line, err := json.Marshal(ev)
		if err != nil {
			return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrInvalidInput, "failed to encode event JSONL", err)
		}
		line = append(line, '\n')
		n, err := bw.Write(line)
		if err != nil {
			return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to write JSONL line", err)
		}
		written += int64(n)
	}
	if err := bw.Flush(); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to flush JSONL segment", err)
	}
	if err := f.Sync(); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to sync JSONL segment", err)
	}
	if err := f.Close(); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to close JSONL segment", err)
	}
	if err := os.Rename(tmpPath, path); err != nil {
		return domain.SegmentRef{}, nil, domain.WrapError(domain.ErrSourceUnavailable, "failed to finalize JSONL segment", err)
	}

	ref := buildSegmentRef(segmentID, filepath.Base(path), domain.SchemaJSONLFormat, sealed, written, hex.EncodeToString(hasher.Sum(nil)))
	return ref, sealed, nil
}

// ReadJSONLSegment reads and cryptographically verifies an immutable JSONL segment.
func ReadJSONLSegment(path string, expected *domain.SegmentRef, allowPrivate bool) ([]domain.RecordedEvent, string, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, "", domain.WrapError(domain.ErrSourceUnavailable, "failed to open JSONL segment", err)
	}
	defer f.Close()

	hasher := sha256.New()
	tee := io.TeeReader(f, hasher)
	scanner := bufio.NewScanner(tee)
	scanner.Buffer(make([]byte, 64*1024), 4*1024*1024)

	var events []domain.RecordedEvent
	prevHash := domain.GenesisHash
	if expected != nil && expected.ChainPrevHash != "" {
		prevHash = expected.ChainPrevHash
	}
	var prevOrdinal uint64
	lineNum := 0

	for scanner.Scan() {
		lineNum++
		line := strings.TrimSpace(scanner.Text())
		if line == "" {
			continue
		}
		var ev domain.RecordedEvent
		if err := json.Unmarshal([]byte(line), &ev); err != nil {
			return nil, "", domain.WrapError(domain.ErrInvalidInput, fmt.Sprintf("malformed JSONL at line %d", lineNum), err)
		}
		if err := verifyEventInChain(ev, prevHash, prevOrdinal, allowPrivate); err != nil {
			return nil, "", err
		}
		prevHash = ev.RecordHash
		prevOrdinal = ev.Ordinal
		events = append(events, ev)
	}
	if err := scanner.Err(); err != nil {
		return nil, "", domain.WrapError(domain.ErrSourceUnavailable, "failed reading JSONL segment", err)
	}
	if len(events) == 0 {
		return nil, "", domain.NewError(domain.ErrInvalidInput, "segment contains zero events")
	}

	fileDigest := hex.EncodeToString(hasher.Sum(nil))
	if expected != nil {
		if err := verifySegmentAgainstRef(events, fileDigest, *expected); err != nil {
			return nil, "", err
		}
	}
	return events, fileDigest, nil
}

// BuildManifest creates a canonical, self-checksummed ReplayManifest from SegmentRefs and events.
func BuildManifest(manifestID, recordingID, effectiveDate string, mode domain.ExecutionMode, prov domain.Provenance, format string, createdAt time.Time, segments []domain.SegmentRef, allEvents []domain.RecordedEvent, allowPrivate bool) (domain.ReplayManifest, error) {
	instSet := map[string]struct{}{}
	srcSet := map[string]struct{}{}
	for _, ev := range allEvents {
		if ev.Instrument != "" && ev.Instrument != "*" {
			instSet[ev.Instrument] = struct{}{}
		}
		if ev.Source != "" {
			srcSet[ev.Source] = struct{}{}
		}
	}
	instruments := make([]string, 0, len(instSet))
	for k := range instSet {
		instruments = append(instruments, k)
	}
	sort.Strings(instruments)

	sources := make([]string, 0, len(srcSet))
	for k := range srcSet {
		sources = append(sources, k)
	}
	sort.Strings(sources)

	var total uint64
	for _, s := range segments {
		total += s.EventCount
	}

	m := domain.ReplayManifest{
		SchemaVersion: domain.SchemaManifestV1,
		ManifestID:    manifestID,
		RecordingID:   recordingID,
		CreatedAt:     createdAt.UTC(),
		EffectiveDate: effectiveDate,
		ExecutionMode: mode,
		Provenance:    prov,
		Format:        format,
		Segments:      segments,
		Instruments:   instruments,
		Sources:       sources,
		TotalEvents:   total,
	}
	digest, err := domain.ComputeManifestSHA256(m)
	if err != nil {
		return domain.ReplayManifest{}, err
	}
	m.ManifestSHA256 = digest
	if err := m.Validate(allowPrivate); err != nil {
		return domain.ReplayManifest{}, err
	}
	return m, nil
}

// WriteManifest atomically writes a validated ReplayManifest JSON file.
func WriteManifest(path string, m domain.ReplayManifest, allowPrivate bool) error {
	if err := m.Validate(allowPrivate); err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return domain.WrapError(domain.ErrSourceUnavailable, "failed to create manifest directory", err)
	}
	raw, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return domain.WrapError(domain.ErrInvalidInput, "failed to marshal manifest", err)
	}
	raw = append(raw, '\n')
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, raw, 0o644); err != nil {
		return domain.WrapError(domain.ErrSourceUnavailable, "failed to write temp manifest", err)
	}
	if err := os.Rename(tmp, path); err != nil {
		_ = os.Remove(tmp)
		return domain.WrapError(domain.ErrSourceUnavailable, "failed to finalize manifest", err)
	}
	return nil
}

// LoadManifest reads and validates a ReplayManifest from disk.
func LoadManifest(path string, allowPrivate bool) (domain.ReplayManifest, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return domain.ReplayManifest{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to read manifest", err)
	}
	var m domain.ReplayManifest
	if err := json.Unmarshal(raw, &m); err != nil {
		return domain.ReplayManifest{}, domain.WrapError(domain.ErrInvalidInput, "malformed manifest JSON", err)
	}
	if err := m.Validate(allowPrivate); err != nil {
		return domain.ReplayManifest{}, err
	}
	return m, nil
}

// LoadAllSegments validates the manifest and reads + verifies every segment it references.
func LoadAllSegments(manifestPath string, allowPrivate bool) (domain.ReplayManifest, []domain.RecordedEvent, error) {
	m, err := LoadManifest(manifestPath, allowPrivate)
	if err != nil {
		return domain.ReplayManifest{}, nil, err
	}
	baseDir := filepath.Dir(manifestPath)
	all := make([]domain.RecordedEvent, 0, m.TotalEvents)
	for _, seg := range m.Segments {
		segPath, err := safeSegmentPath(baseDir, seg.Path)
		if err != nil {
			return domain.ReplayManifest{}, nil, err
		}
		var segEvents []domain.RecordedEvent
		switch seg.Format {
		case domain.SchemaJSONLFormat:
			segEvents, _, err = ReadJSONLSegment(segPath, &seg, allowPrivate)
		case domain.SchemaBinaryFormat:
			segEvents, _, err = ReadBinarySegment(segPath, &seg, allowPrivate)
		default:
			return domain.ReplayManifest{}, nil, domain.NewError(domain.ErrUnsupportedCapability, fmt.Sprintf("unsupported segment format %q", seg.Format))
		}
		if err != nil {
			return domain.ReplayManifest{}, nil, err
		}
		all = append(all, segEvents...)
	}
	if uint64(len(all)) != m.TotalEvents {
		return domain.ReplayManifest{}, nil, domain.NewError(domain.ErrChecksumMismatch, "loaded event count does not match manifest total_events")
	}
	return m, all, nil
}

func safeSegmentPath(baseDir, relPath string) (string, error) {
	if filepath.IsAbs(relPath) {
		return "", domain.NewError(domain.ErrInvalidInput, "segment path must be relative to manifest directory")
	}
	clean := filepath.Clean(relPath)
	if clean == ".." || strings.HasPrefix(clean, ".."+string(os.PathSeparator)) {
		return "", domain.NewError(domain.ErrPermissionDenied, "segment path escapes manifest directory")
	}
	return filepath.Join(baseDir, clean), nil
}

func prepareAndSealEvents(events []domain.RecordedEvent, opts SegmentWriterOptions) ([]domain.RecordedEvent, error) {
	sealed := make([]domain.RecordedEvent, len(events))
	prevHash := opts.InitialPrevHash
	if prevHash == "" {
		prevHash = domain.GenesisHash
	}
	var prevOrd uint64
	for i, ev := range events {
		if opts.StartOrdinal > 0 {
			ev.Ordinal = opts.StartOrdinal + uint64(i)
		}
		if err := ev.Validate(opts.AllowPrivate); err != nil {
			return nil, err
		}
		if prevOrd > 0 && ev.Ordinal <= prevOrd {
			return nil, domain.NewError(domain.ErrOrderViolation, fmt.Sprintf("non-monotonic ordinal %d after %d", ev.Ordinal, prevOrd))
		}
		s, err := domain.SealEvent(ev, prevHash)
		if err != nil {
			return nil, err
		}
		sealed[i] = s
		prevHash = s.RecordHash
		prevOrd = s.Ordinal
	}
	return sealed, nil
}

func verifyEventInChain(ev domain.RecordedEvent, expectedPrevHash string, prevOrdinal uint64, allowPrivate bool) error {
	if err := ev.Validate(allowPrivate); err != nil {
		return err
	}
	if prevOrdinal > 0 && ev.Ordinal <= prevOrdinal {
		return domain.NewError(domain.ErrOrderViolation, fmt.Sprintf("non-monotonic ordinal %d after %d", ev.Ordinal, prevOrdinal))
	}
	if ev.PrevHash != expectedPrevHash {
		return domain.NewError(domain.ErrChecksumMismatch, fmt.Sprintf("hash chain broken at ordinal %d", ev.Ordinal))
	}
	computed, err := domain.ComputeRecordHash(ev, expectedPrevHash)
	if err != nil {
		return err
	}
	if ev.RecordHash != computed {
		return domain.NewError(domain.ErrChecksumMismatch, fmt.Sprintf("record_hash mismatch at ordinal %d", ev.Ordinal))
	}
	return nil
}

func verifySegmentAgainstRef(events []domain.RecordedEvent, fileDigest string, ref domain.SegmentRef) error {
	if ref.SHA256 != "" && fileDigest != ref.SHA256 {
		return domain.NewError(domain.ErrChecksumMismatch, fmt.Sprintf("segment %q sha256 mismatch", ref.ID))
	}
	if uint64(len(events)) != ref.EventCount {
		return domain.NewError(domain.ErrChecksumMismatch, fmt.Sprintf("segment %q event count mismatch", ref.ID))
	}
	first := events[0]
	last := events[len(events)-1]
	if first.Ordinal != ref.FirstOrdinal || last.Ordinal != ref.LastOrdinal {
		return domain.NewError(domain.ErrOrderViolation, fmt.Sprintf("segment %q ordinal bounds mismatch", ref.ID))
	}
	if ref.ChainHeadHash != "" && first.RecordHash != ref.ChainHeadHash {
		return domain.NewError(domain.ErrChecksumMismatch, fmt.Sprintf("segment %q chain_head_hash mismatch", ref.ID))
	}
	if ref.ChainTailHash != "" && last.RecordHash != ref.ChainTailHash {
		return domain.NewError(domain.ErrChecksumMismatch, fmt.Sprintf("segment %q chain_tail_hash mismatch", ref.ID))
	}
	return nil
}

func buildSegmentRef(id, relPath, format string, sealed []domain.RecordedEvent, byteSize int64, fileSHA string) domain.SegmentRef {
	first := sealed[0]
	last := sealed[len(sealed)-1]
	var firstEvTS, lastEvTS *time.Time
	firstRecv := first.ReceiveTS.UTC()
	lastRecv := last.ReceiveTS.UTC()
	for _, ev := range sealed {
		if ev.ReceiveTS.Before(firstRecv) {
			firstRecv = ev.ReceiveTS.UTC()
		}
		if ev.ReceiveTS.After(lastRecv) {
			lastRecv = ev.ReceiveTS.UTC()
		}
		if ev.EventTS != nil {
			t := ev.EventTS.UTC()
			if firstEvTS == nil || t.Before(*firstEvTS) {
				firstEvTS = domain.PtrTime(t)
			}
			if lastEvTS == nil || t.After(*lastEvTS) {
				lastEvTS = domain.PtrTime(t)
			}
		}
	}
	return domain.SegmentRef{
		ID:             id,
		Path:           relPath,
		Format:         format,
		EventCount:     uint64(len(sealed)),
		FirstOrdinal:   first.Ordinal,
		LastOrdinal:    last.Ordinal,
		FirstEventTS:   firstEvTS,
		LastEventTS:    lastEvTS,
		FirstReceiveTS: firstRecv,
		LastReceiveTS:  lastRecv,
		ByteSize:       byteSize,
		SHA256:         fileSHA,
		ChainPrevHash:  first.PrevHash,
		ChainHeadHash:  first.RecordHash,
		ChainTailHash:  last.RecordHash,
	}
}
