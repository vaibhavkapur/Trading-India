package store

import (
	"bufio"
	"encoding/json"
	"os"
	"path/filepath"
	"sync"

	"trading-india/paper-trading-platform/internal/domain"
)

// WALRecordType classifies durable state-change records for restart recovery.
type WALRecordType string

const (
	WALCreateAccount WALRecordType = "CREATE_ACCOUNT"
	WALOrder         WALRecordType = "ORDER"
	WALFill          WALRecordType = "FILL"
	WALLedgerEntry   WALRecordType = "LEDGER_ENTRY"
)

// WALRecord is a single append-only JSONL record persisted by FileWALStore.
type WALRecord struct {
	Type    WALRecordType   `json:"type"`
	Payload json.RawMessage `json:"payload"`
}

// Store persists accounts, orders, fills, and immutable ledger entries.
type Store interface {
	Append(recordType WALRecordType, payload any) error
	ReadAll() ([]WALRecord, error)
	Reset() error
	Kind() string
}

// MemoryStore keeps records in memory for fast deterministic offline tests.
type MemoryStore struct {
	mu      sync.Mutex
	records []WALRecord
}

func NewMemoryStore() *MemoryStore {
	return &MemoryStore{records: make([]WALRecord, 0, 64)}
}

func (m *MemoryStore) Kind() string { return "memory" }

func (m *MemoryStore) Append(recordType WALRecordType, payload any) error {
	raw, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.records = append(m.records, WALRecord{Type: recordType, Payload: raw})
	return nil
}

func (m *MemoryStore) ReadAll() ([]WALRecord, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	out := make([]WALRecord, len(m.records))
	copy(out, m.records)
	return out, nil
}

func (m *MemoryStore) Reset() error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.records = m.records[:0]
	return nil
}

// FileWALStore writes newline-delimited JSON records to a local file with fsync for restart verification.
type FileWALStore struct {
	mu   sync.Mutex
	path string
}

func NewFileWALStore(path string) (*FileWALStore, error) {
	if err := os.MkdirAll(filepath.Dir(path), 0o750); err != nil {
		return nil, err
	}
	return &FileWALStore{path: path}, nil
}

func (f *FileWALStore) Kind() string { return "file_wal" }

func (f *FileWALStore) Append(recordType WALRecordType, payload any) error {
	raw, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	line, err := json.Marshal(WALRecord{Type: recordType, Payload: raw})
	if err != nil {
		return err
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	file, err := os.OpenFile(f.path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return err
	}
	defer file.Close()
	if _, err := file.Write(append(line, '\n')); err != nil {
		return err
	}
	return file.Sync()
}

func (f *FileWALStore) ReadAll() ([]WALRecord, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	file, err := os.Open(f.path)
	if os.IsNotExist(err) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	defer file.Close()
	var records []WALRecord
	sc := bufio.NewScanner(file)
	sc.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	for sc.Scan() {
		line := sc.Bytes()
		if len(line) == 0 {
			continue
		}
		var rec WALRecord
		if err := json.Unmarshal(line, &rec); err != nil {
			return nil, domain.NewError(domain.ErrCodeInvalidInput, "corrupted WAL record", map[string]string{"path": f.path})
		}
		records = append(records, rec)
	}
	if err := sc.Err(); err != nil {
		return nil, err
	}
	return records, nil
}

func (f *FileWALStore) Reset() error {
	f.mu.Lock()
	defer f.mu.Unlock()
	err := os.Remove(f.path)
	if os.IsNotExist(err) {
		return nil
	}
	return err
}

// PostgresAdapterBoundary fails closed in offline zero-dependency builds when a PostgreSQL DSN is requested,
// explicitly documenting the schema migration (migrations/001_init.sql) and missing driver capability.
type PostgresAdapterBoundary struct {
	DSN string
}

func NewPostgresAdapterBoundary(dsn string) (*PostgresAdapterBoundary, error) {
	if dsn == "" {
		return nil, domain.NewError(domain.ErrCodeInvalidInput, "PTP_POSTGRES_DSN is empty", nil)
	}
	return nil, domain.NewError(
		domain.ErrCodeMissingCapability,
		"PostgreSQL wire driver is not linked in the offline stdlib build; use FileWALStore or MemoryStore for MVP, or link pgx against migrations/001_init.sql",
		map[string]string{"migration": "migrations/001_init.sql"},
	)
}
