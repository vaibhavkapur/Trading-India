// Package audit implements an append-only, tamper-evident SHA-256 hash-chained
// decision and control-plane audit log (M4).
package audit

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/domain"
	"github.com/vaibhavkapur/trading-india/sebi-algo-compliance-engine/internal/redact"
)

const genesisHash = "0000000000000000000000000000000000000000000000000000000000000000"

// VerificationReport summarizes the integrity check of the audit hash chain.
type VerificationReport struct {
	Valid          bool      `json:"valid"`
	RecordsChecked int64     `json:"records_checked"`
	LastSequence   int64     `json:"last_sequence"`
	LastHash       string    `json:"last_hash"`
	FailureAtSeq   int64     `json:"failure_at_sequence,omitempty"`
	FailureReason  string    `json:"failure_reason,omitempty"`
	VerifiedAtUTC  time.Time `json:"verified_at_utc"`
}

// Log is a thread-safe append-only immutable audit log backed by memory and
// optionally an fsync'd JSONL file.
type Log struct {
	mu       sync.Mutex
	filePath string
	records  []domain.AuditRecord
	lastHash string
	lastSeq  int64
}

// Open initializes an Audit Log. When filePath is non-empty, existing records
// are loaded and verified when verifyOnBoot is true.
func Open(filePath string, verifyOnBoot bool) (*Log, error) {
	l := &Log{
		filePath: filePath,
		lastHash: genesisHash,
	}
	if filePath != "" {
		if err := l.loadFromFileLocked(); err != nil {
			return nil, err
		}
		if verifyOnBoot {
			rep := l.verifyLocked(time.Now().UTC())
			if !rep.Valid {
				return nil, domain.NewError(
					domain.CodeAuditIntegrityFailed,
					"audit log integrity failed at sequence %d: %s",
					rep.FailureAtSeq, rep.FailureReason,
				)
			}
		}
	}
	return l, nil
}

// Append seals rec with sequence number, previous hash, and SHA-256 record_hash,
// scrubbing any sensitive text before appending and syncing to disk.
func (l *Log) Append(rec domain.AuditRecord) (domain.AuditRecord, error) {
	l.mu.Lock()
	defer l.mu.Unlock()

	rec.SchemaVersion = domain.SchemaAuditRecord
	rec.Sequence = l.lastSeq + 1
	if rec.TimestampUTC.IsZero() {
		rec.TimestampUTC = time.Now().UTC()
	} else {
		rec.TimestampUTC = rec.TimestampUTC.UTC()
	}
	rec.Summary = redact.Text(rec.Summary)
	rec.PrevHash = l.lastHash
	if rec.RecordID == "" {
		rec.RecordID = domain.StableID("aud", fmt.Sprintf("%d", rec.Sequence), rec.CorrelationID, rec.TimestampUTC.Format(time.RFC3339Nano))
	}

	hash, err := computeRecordHash(rec)
	if err != nil {
		return domain.AuditRecord{}, err
	}
	rec.RecordHash = hash

	if l.filePath != "" {
		if err := l.appendFileLocked(rec); err != nil {
			return domain.AuditRecord{}, err
		}
	}

	l.records = append(l.records, rec)
	l.lastSeq = rec.Sequence
	l.lastHash = rec.RecordHash
	return rec, nil
}

// Verify re-reads from disk (if file-backed) and checks every sequence number,
// prev_hash link, and SHA-256 record_hash from genesis.
func (l *Log) Verify(now time.Time) (VerificationReport, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.filePath != "" {
		if err := l.loadFromFileLocked(); err != nil {
			return VerificationReport{
				Valid:         false,
				FailureReason: err.Error(),
				VerifiedAtUTC: now.UTC(),
			}, err
		}
	}
	rep := l.verifyLocked(now)
	if !rep.Valid {
		return rep, domain.NewError(
			domain.CodeAuditIntegrityFailed,
			"audit chain verification failed at sequence %d: %s",
			rep.FailureAtSeq, rep.FailureReason,
		)
	}
	return rep, nil
}

// List returns a copy of all audit records (optionally capped to the last limit records).
func (l *Log) List(limit int) []domain.AuditRecord {
	l.mu.Lock()
	defer l.mu.Unlock()
	if limit <= 0 || limit >= len(l.records) {
		out := make([]domain.AuditRecord, len(l.records))
		copy(out, l.records)
		return out
	}
	start := len(l.records) - limit
	out := make([]domain.AuditRecord, limit)
	copy(out, l.records[start:])
	return out
}

// Count returns the total number of immutable audit records stored.
func (l *Log) Count() int64 {
	l.mu.Lock()
	defer l.mu.Unlock()
	return l.lastSeq
}

func (l *Log) verifyLocked(now time.Time) VerificationReport {
	prev := genesisHash
	var lastSeq int64
	for i, r := range l.records {
		wantSeq := int64(i + 1)
		if r.Sequence != wantSeq {
			return VerificationReport{
				Valid:          false,
				RecordsChecked: int64(i),
				LastSequence:   lastSeq,
				LastHash:       prev,
				FailureAtSeq:   r.Sequence,
				FailureReason:  fmt.Sprintf("sequence gap: expected %d, got %d", wantSeq, r.Sequence),
				VerifiedAtUTC:  now.UTC(),
			}
		}
		if r.PrevHash != prev {
			return VerificationReport{
				Valid:          false,
				RecordsChecked: int64(i),
				LastSequence:   lastSeq,
				LastHash:       prev,
				FailureAtSeq:   r.Sequence,
				FailureReason:  "prev_hash mismatch (broken hash chain)",
				VerifiedAtUTC:  now.UTC(),
			}
		}
		wantHash, err := computeRecordHash(r)
		if err != nil || wantHash != r.RecordHash {
			return VerificationReport{
				Valid:          false,
				RecordsChecked: int64(i),
				LastSequence:   lastSeq,
				LastHash:       prev,
				FailureAtSeq:   r.Sequence,
				FailureReason:  "record_hash mismatch (payload tampered)",
				VerifiedAtUTC:  now.UTC(),
			}
		}
		prev = r.RecordHash
		lastSeq = r.Sequence
	}
	return VerificationReport{
		Valid:          true,
		RecordsChecked: int64(len(l.records)),
		LastSequence:   lastSeq,
		LastHash:       prev,
		VerifiedAtUTC:  now.UTC(),
	}
}

func computeRecordHash(r domain.AuditRecord) (string, error) {
	clone := r
	clone.RecordHash = ""
	b, err := json.Marshal(clone)
	if err != nil {
		return "", domain.WrapError(domain.CodeAuditIntegrityFailed, err, "marshal audit record")
	}
	return domain.StableDigest(b), nil
}

func (l *Log) loadFromFileLocked() error {
	f, err := os.Open(l.filePath)
	if os.IsNotExist(err) {
		l.records = nil
		l.lastSeq = 0
		l.lastHash = genesisHash
		return nil
	}
	if err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "open audit log %s", l.filePath)
	}
	defer f.Close()

	var loaded []domain.AuditRecord
	scanner := bufio.NewScanner(f)
	scanner.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	lineNo := 0
	for scanner.Scan() {
		lineNo++
		line := scanner.Bytes()
		if len(line) == 0 {
			continue
		}
		var rec domain.AuditRecord
		if err := json.Unmarshal(line, &rec); err != nil {
			return domain.WrapError(domain.CodeAuditIntegrityFailed, err, "corrupt audit JSON at line %d", lineNo)
		}
		loaded = append(loaded, rec)
	}
	if err := scanner.Err(); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "scan audit log %s", l.filePath)
	}
	l.records = loaded
	if len(loaded) > 0 {
		last := loaded[len(loaded)-1]
		l.lastSeq = last.Sequence
		l.lastHash = last.RecordHash
	} else {
		l.lastSeq = 0
		l.lastHash = genesisHash
	}
	return nil
}

func (l *Log) appendFileLocked(rec domain.AuditRecord) error {
	if err := os.MkdirAll(filepath.Dir(l.filePath), 0o755); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "create audit dir")
	}
	f, err := os.OpenFile(l.filePath, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "open audit log for append")
	}
	defer f.Close()

	b, err := json.Marshal(rec)
	if err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "marshal audit line")
	}
	b = append(b, '\n')
	if _, err := f.Write(b); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "write audit line")
	}
	if err := f.Sync(); err != nil {
		return domain.WrapError(domain.CodeSourceUnavailable, err, "sync audit log")
	}
	return nil
}
