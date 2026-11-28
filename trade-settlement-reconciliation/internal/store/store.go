package store

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"sync"

	"trading-india/trade-settlement-reconciliation/internal/domain"
)

// IngestResult reports whether an import was newly persisted or idempotently skipped.
type IngestResult struct {
	Duplicate        bool                  `json:"duplicate"`
	Artifact         domain.SourceArtifact `json:"artifact"`
	RecordsPersisted int                   `json:"records_persisted"`
	RecordsDuplicate int                   `json:"records_duplicate"`
}

// Store defines the persistence boundary for immutable ledger records, runs, and review evidence.
type Store interface {
	IngestTrades(ctx context.Context, artifact domain.SourceArtifact, trades []domain.TradeRecord) (IngestResult, error)
	IngestContractNotes(ctx context.Context, artifact domain.SourceArtifact, lines []domain.ContractNoteLine) (IngestResult, error)
	IngestCashLedger(ctx context.Context, artifact domain.SourceArtifact, entries []domain.CashLedgerEntry) (IngestResult, error)

	// OverwriteTrade always rejects mutating historical records.
	OverwriteTrade(ctx context.Context, trade domain.TradeRecord) error

	ListSources(ctx context.Context) ([]domain.SourceArtifact, error)
	ListTrades(ctx context.Context) ([]domain.TradeRecord, error)
	ListContractNotes(ctx context.Context) ([]domain.ContractNoteLine, error)
	ListCashLedger(ctx context.Context) ([]domain.CashLedgerEntry, error)

	SaveRun(ctx context.Context, run domain.ReconciliationRun) error
	ListRuns(ctx context.Context) ([]domain.ReconciliationRun, error)
	LatestRun(ctx context.Context) (*domain.ReconciliationRun, error)

	AppendEvidence(ctx context.Context, ev domain.ReviewEvidence) error
	ListEvidence(ctx context.Context, breakID string) ([]domain.ReviewEvidence, error)
	AllEvidence(ctx context.Context) (map[string][]domain.ReviewEvidence, error)
}

type journalState struct {
	SchemaVersion string                              `json:"schema_version"`
	Sources       map[string]domain.SourceArtifact    `json:"sources"` // keyed by ContentSHA256
	Trades        map[string]domain.TradeRecord       `json:"trades"`
	ContractNotes map[string]domain.ContractNoteLine  `json:"contract_notes"`
	CashLedger    map[string]domain.CashLedgerEntry   `json:"cash_ledger"`
	Runs          map[string]domain.ReconciliationRun `json:"runs"`
	RunOrder      []string                            `json:"run_order"`
	Evidence      map[string][]domain.ReviewEvidence  `json:"evidence"` // keyed by BreakID
}

type integrityEnvelope struct {
	SHA256  string          `json:"sha256"`
	Payload json.RawMessage `json:"payload"`
}

func emptyState() journalState {
	return journalState{
		SchemaVersion: domain.SchemaVersion,
		Sources:       make(map[string]domain.SourceArtifact),
		Trades:        make(map[string]domain.TradeRecord),
		ContractNotes: make(map[string]domain.ContractNoteLine),
		CashLedger:    make(map[string]domain.CashLedgerEntry),
		Runs:          make(map[string]domain.ReconciliationRun),
		Evidence:      make(map[string][]domain.ReviewEvidence),
	}
}

// FileStore provides a durable, atomic, checksum-verified, append-only local store.
type FileStore struct {
	mu    sync.Mutex
	dir   string
	path  string
	state journalState
}

// NewFileStore opens or initializes a FileStore under dir.
func NewFileStore(dir string) (*FileStore, error) {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, domain.NewError(domain.ErrSourceUnavailable, fmt.Sprintf("unable to create data dir %q: %v", dir, err))
	}
	fs := &FileStore{
		dir:   dir,
		path:  filepath.Join(dir, "ledger_store.json"),
		state: emptyState(),
	}
	if err := fs.load(); err != nil {
		return nil, err
	}
	return fs, nil
}

func (f *FileStore) load() error {
	raw, err := os.ReadFile(f.path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return domain.NewError(domain.ErrSourceUnavailable, fmt.Sprintf("failed reading store: %v", err))
	}
	var env integrityEnvelope
	if err := json.Unmarshal(raw, &env); err != nil {
		return domain.NewError(domain.ErrSourceUnavailable, fmt.Sprintf("corrupt store envelope: %v", err))
	}
	if domain.SHA256Hex(env.Payload) != env.SHA256 {
		return domain.NewError(domain.ErrSourceUnavailable, "store checksum verification failed (possible tampering or corruption)")
	}
	st := emptyState()
	if err := json.Unmarshal(env.Payload, &st); err != nil {
		return domain.NewError(domain.ErrSourceUnavailable, fmt.Sprintf("corrupt store payload: %v", err))
	}
	if st.SchemaVersion != domain.SchemaVersion {
		return domain.NewError(domain.ErrInvalidInput, fmt.Sprintf("store schema mismatch: got %q, want %s", st.SchemaVersion, domain.SchemaVersion))
	}
	f.state = st
	return nil
}

func (f *FileStore) persist() error {
	payload, err := json.Marshal(f.state)
	if err != nil {
		return err
	}
	env := integrityEnvelope{
		SHA256:  domain.SHA256Hex(payload),
		Payload: payload,
	}
	out, err := json.Marshal(env)
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(f.dir, ".ledger-*.tmp")
	if err != nil {
		return domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	tmpName := tmp.Name()
	defer os.Remove(tmpName)
	if _, err := tmp.Write(out); err != nil {
		_ = tmp.Close()
		return domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		return domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	if err := tmp.Close(); err != nil {
		return domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	if err := os.Rename(tmpName, f.path); err != nil {
		return domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	return nil
}

func (f *FileStore) IngestTrades(ctx context.Context, artifact domain.SourceArtifact, trades []domain.TradeRecord) (IngestResult, error) {
	if err := ctx.Err(); err != nil {
		return IngestResult{}, domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	f.mu.Lock()
	defer f.mu.Unlock()

	if existing, dup := f.state.Sources[artifact.ContentSHA256]; dup {
		return IngestResult{
			Duplicate:        true,
			Artifact:         existing,
			RecordsPersisted: 0,
			RecordsDuplicate: len(trades),
		}, nil
	}
	// Verify no historical TradeID overwrite with different payload.
	for _, t := range trades {
		if existing, exists := f.state.Trades[t.TradeID]; exists {
			if existing.SourceHash != t.SourceHash {
				return IngestResult{}, domain.NewError(domain.ErrImmutableRecord,
					fmt.Sprintf("trade_id %q already exists from source %s; historical overwrite is forbidden", t.TradeID, existing.SourceHash[:12]))
			}
		}
	}
	f.state.Sources[artifact.ContentSHA256] = artifact
	for _, t := range trades {
		f.state.Trades[t.TradeID] = t
	}
	if err := f.persist(); err != nil {
		return IngestResult{}, err
	}
	return IngestResult{
		Duplicate:        false,
		Artifact:         artifact,
		RecordsPersisted: len(trades),
	}, nil
}

func (f *FileStore) IngestContractNotes(ctx context.Context, artifact domain.SourceArtifact, lines []domain.ContractNoteLine) (IngestResult, error) {
	if err := ctx.Err(); err != nil {
		return IngestResult{}, domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	f.mu.Lock()
	defer f.mu.Unlock()

	if existing, dup := f.state.Sources[artifact.ContentSHA256]; dup {
		return IngestResult{
			Duplicate:        true,
			Artifact:         existing,
			RecordsPersisted: 0,
			RecordsDuplicate: len(lines),
		}, nil
	}
	for _, l := range lines {
		if existing, exists := f.state.ContractNotes[l.LineID]; exists {
			if existing.SourceHash != l.SourceHash {
				return IngestResult{}, domain.NewError(domain.ErrImmutableRecord,
					fmt.Sprintf("contract note line_id %q already exists; historical overwrite is forbidden", l.LineID))
			}
		}
	}
	f.state.Sources[artifact.ContentSHA256] = artifact
	for _, l := range lines {
		f.state.ContractNotes[l.LineID] = l
	}
	if err := f.persist(); err != nil {
		return IngestResult{}, err
	}
	return IngestResult{
		Duplicate:        false,
		Artifact:         artifact,
		RecordsPersisted: len(lines),
	}, nil
}

func (f *FileStore) IngestCashLedger(ctx context.Context, artifact domain.SourceArtifact, entries []domain.CashLedgerEntry) (IngestResult, error) {
	if err := ctx.Err(); err != nil {
		return IngestResult{}, domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	f.mu.Lock()
	defer f.mu.Unlock()

	if existing, dup := f.state.Sources[artifact.ContentSHA256]; dup {
		return IngestResult{
			Duplicate:        true,
			Artifact:         existing,
			RecordsPersisted: 0,
			RecordsDuplicate: len(entries),
		}, nil
	}
	for _, e := range entries {
		if existing, exists := f.state.CashLedger[e.EntryID]; exists {
			if existing.SourceHash != e.SourceHash {
				return IngestResult{}, domain.NewError(domain.ErrImmutableRecord,
					fmt.Sprintf("cash ledger entry_id %q already exists; historical overwrite is forbidden", e.EntryID))
			}
		}
	}
	f.state.Sources[artifact.ContentSHA256] = artifact
	for _, e := range entries {
		f.state.CashLedger[e.EntryID] = e
	}
	if err := f.persist(); err != nil {
		return IngestResult{}, err
	}
	return IngestResult{
		Duplicate:        false,
		Artifact:         artifact,
		RecordsPersisted: len(entries),
	}, nil
}

func (f *FileStore) OverwriteTrade(_ context.Context, trade domain.TradeRecord) error {
	return domain.NewError(domain.ErrImmutableRecord,
		fmt.Sprintf("cannot overwrite historical trade %q: normalized ledger is append-only", trade.TradeID))
}

func (f *FileStore) ListSources(_ context.Context) ([]domain.SourceArtifact, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make([]domain.SourceArtifact, 0, len(f.state.Sources))
	for _, s := range f.state.Sources {
		out = append(out, s)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].SourceID < out[j].SourceID })
	return out, nil
}

func (f *FileStore) ListTrades(_ context.Context) ([]domain.TradeRecord, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make([]domain.TradeRecord, 0, len(f.state.Trades))
	for _, t := range f.state.Trades {
		out = append(out, t)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].TradeID < out[j].TradeID })
	return out, nil
}

func (f *FileStore) ListContractNotes(_ context.Context) ([]domain.ContractNoteLine, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make([]domain.ContractNoteLine, 0, len(f.state.ContractNotes))
	for _, c := range f.state.ContractNotes {
		out = append(out, c)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].LineID < out[j].LineID })
	return out, nil
}

func (f *FileStore) ListCashLedger(_ context.Context) ([]domain.CashLedgerEntry, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make([]domain.CashLedgerEntry, 0, len(f.state.CashLedger))
	for _, c := range f.state.CashLedger {
		out = append(out, c)
	}
	sort.Slice(out, func(i, j int) bool { return out[i].EntryID < out[j].EntryID })
	return out, nil
}

func (f *FileStore) SaveRun(ctx context.Context, run domain.ReconciliationRun) error {
	if err := ctx.Err(); err != nil {
		return domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	if _, exists := f.state.Runs[run.RunID]; !exists {
		f.state.RunOrder = append(f.state.RunOrder, run.RunID)
	}
	f.state.Runs[run.RunID] = run
	return f.persist()
}

func (f *FileStore) ListRuns(_ context.Context) ([]domain.ReconciliationRun, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make([]domain.ReconciliationRun, 0, len(f.state.RunOrder))
	for _, id := range f.state.RunOrder {
		if r, ok := f.state.Runs[id]; ok {
			out = append(out, r)
		}
	}
	return out, nil
}

func (f *FileStore) LatestRun(_ context.Context) (*domain.ReconciliationRun, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	if len(f.state.RunOrder) == 0 {
		return nil, nil
	}
	r := f.state.Runs[f.state.RunOrder[len(f.state.RunOrder)-1]]
	return &r, nil
}

func (f *FileStore) AppendEvidence(ctx context.Context, ev domain.ReviewEvidence) error {
	if err := ctx.Err(); err != nil {
		return domain.NewError(domain.ErrSourceUnavailable, err.Error())
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	chain := f.state.Evidence[ev.BreakID]
	for _, existing := range chain {
		if existing.EvidenceID == ev.EvidenceID || existing.SequenceNo == ev.SequenceNo {
			return domain.NewError(domain.ErrImmutableRecord,
				fmt.Sprintf("evidence sequence %d already recorded for break %q; evidence is immutable", ev.SequenceNo, ev.BreakID))
		}
	}
	f.state.Evidence[ev.BreakID] = append(chain, ev)
	return f.persist()
}

func (f *FileStore) ListEvidence(_ context.Context, breakID string) ([]domain.ReviewEvidence, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	chain := f.state.Evidence[breakID]
	out := make([]domain.ReviewEvidence, len(chain))
	copy(out, chain)
	return out, nil
}

func (f *FileStore) AllEvidence(_ context.Context) (map[string][]domain.ReviewEvidence, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	out := make(map[string][]domain.ReviewEvidence, len(f.state.Evidence))
	for k, v := range f.state.Evidence {
		cp := make([]domain.ReviewEvidence, len(v))
		copy(cp, v)
		out[k] = cp
	}
	return out, nil
}
