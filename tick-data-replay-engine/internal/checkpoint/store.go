// Package checkpoint provides atomic, checksummed ReplayCursor persistence
// for zero-skip, zero-duplicate pause and resume.
package checkpoint

import (
	"encoding/json"
	"os"
	"path/filepath"
	"sort"
	"time"

	"trading-india/tick-data-replay-engine/internal/domain"
)

// Save atomically seals and writes a ReplayCursor to disk with SHA-256 integrity verification.
func Save(path string, cursor domain.ReplayCursor) (domain.ReplayCursor, error) {
	cursor.SchemaVersion = domain.SchemaCursorV1
	if cursor.SavedAt.IsZero() {
		cursor.SavedAt = time.Now().UTC()
	} else {
		cursor.SavedAt = cursor.SavedAt.UTC()
	}
	if cursor.SourceSeqState == nil {
		cursor.SourceSeqState = map[string]uint64{}
	}
	// Keep dedup keys canonically sorted for deterministic cursor hashing.
	if len(cursor.SeenDedupKeys) > 1 {
		sort.Strings(cursor.SeenDedupKeys)
	}
	digest, err := domain.ComputeCursorSHA256(cursor)
	if err != nil {
		return domain.ReplayCursor{}, err
	}
	cursor.CursorSHA256 = digest
	if err := cursor.Validate(); err != nil {
		return domain.ReplayCursor{}, err
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to create checkpoint dir", err)
	}
	raw, err := json.MarshalIndent(cursor, "", "  ")
	if err != nil {
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrCorruptCheckpoint, "failed to encode checkpoint", err)
	}
	raw = append(raw, '\n')
	tmp := path + ".tmp"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
	if err != nil {
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to open temp checkpoint", err)
	}
	if _, err := f.Write(raw); err != nil {
		_ = f.Close()
		_ = os.Remove(tmp)
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to write checkpoint", err)
	}
	if err := f.Sync(); err != nil {
		_ = f.Close()
		_ = os.Remove(tmp)
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to fsync checkpoint", err)
	}
	if err := f.Close(); err != nil {
		_ = os.Remove(tmp)
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to close checkpoint", err)
	}
	if err := os.Rename(tmp, path); err != nil {
		_ = os.Remove(tmp)
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to rename checkpoint", err)
	}
	return cursor, nil
}

// Load reads and verifies a ReplayCursor from disk, failing closed on corruption or manifest mismatch.
func Load(path string, expectedManifest *domain.ReplayManifest) (domain.ReplayCursor, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrSourceUnavailable, "failed to read checkpoint file", err)
	}
	var cursor domain.ReplayCursor
	if err := json.Unmarshal(raw, &cursor); err != nil {
		return domain.ReplayCursor{}, domain.WrapError(domain.ErrCorruptCheckpoint, "malformed checkpoint JSON", err)
	}
	if err := cursor.Validate(); err != nil {
		return domain.ReplayCursor{}, err
	}
	if expectedManifest != nil {
		if cursor.ManifestID != expectedManifest.ManifestID || cursor.ManifestSHA256 != expectedManifest.ManifestSHA256 {
			return domain.ReplayCursor{}, domain.NewError(domain.ErrChecksumMismatch, "checkpoint manifest_id or manifest_sha256 does not match target manifest")
		}
	}
	if cursor.SourceSeqState == nil {
		cursor.SourceSeqState = map[string]uint64{}
	}
	return cursor, nil
}
