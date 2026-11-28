package store

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"sync"

	"trading-india/smart-order-router/internal/domain"
)

// JournalStore defines durable persistence for route decisions and dispatch states.
type JournalStore interface {
	SaveDecision(dec domain.RouteDecision) error
	SaveDispatch(entry domain.DispatchJournalEntry) error
	GetDispatch(clientOrderID string) (domain.DispatchJournalEntry, bool)
	ListDispatches() []domain.DispatchJournalEntry
	DecisionCount() int
}

type journalRecord struct {
	Kind     string                       `json:"kind"`
	Decision *domain.RouteDecision        `json:"decision,omitempty"`
	Dispatch *domain.DispatchJournalEntry `json:"dispatch,omitempty"`
}

// FileJournalStore persists append-only JSONL records on disk (or in-memory if path is empty)
// and replays them on startup to recover ambiguous-ack locks and idempotency state across restarts.
type FileJournalStore struct {
	mu         sync.RWMutex
	path       string
	decisions  map[string]domain.RouteDecision
	dispatches map[string]domain.DispatchJournalEntry
}

func NewFileJournalStore(path string) (*FileJournalStore, error) {
	s := &FileJournalStore{
		path:       path,
		decisions:  make(map[string]domain.RouteDecision),
		dispatches: make(map[string]domain.DispatchJournalEntry),
	}
	if path != "" {
		if err := s.load(); err != nil {
			return nil, err
		}
	}
	return s, nil
}

func (s *FileJournalStore) load() error {
	f, err := os.Open(s.path)
	if err != nil {
		if os.IsNotExist(err) {
			return nil
		}
		return fmt.Errorf("open journal %s: %w", s.path, err)
	}
	defer f.Close()

	scanner := bufio.NewScanner(f)
	scanner.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	lineNo := 0
	for scanner.Scan() {
		lineNo++
		line := scanner.Bytes()
		if len(line) == 0 {
			continue
		}
		var rec journalRecord
		if err := json.Unmarshal(line, &rec); err != nil {
			return fmt.Errorf("parse journal %s line %d: %w", s.path, lineNo, err)
		}
		switch rec.Kind {
		case "decision":
			if rec.Decision != nil {
				s.decisions[rec.Decision.DecisionID] = *rec.Decision
			}
		case "dispatch":
			if rec.Dispatch != nil {
				s.dispatches[rec.Dispatch.ClientOrderID] = *rec.Dispatch
			}
		}
	}
	return scanner.Err()
}

func (s *FileJournalStore) appendRecord(rec journalRecord) error {
	if s.path == "" {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(s.path), 0o755); err != nil {
		return fmt.Errorf("mkdir journal dir: %w", err)
	}
	f, err := os.OpenFile(s.path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return fmt.Errorf("open journal for append: %w", err)
	}
	defer f.Close()
	data, err := json.Marshal(rec)
	if err != nil {
		return err
	}
	if _, err := f.Write(append(data, '\n')); err != nil {
		return err
	}
	return f.Sync()
}

func (s *FileJournalStore) SaveDecision(dec domain.RouteDecision) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.appendRecord(journalRecord{Kind: "decision", Decision: &dec}); err != nil {
		return err
	}
	s.decisions[dec.DecisionID] = dec
	return nil
}

func (s *FileJournalStore) SaveDispatch(entry domain.DispatchJournalEntry) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if err := s.appendRecord(journalRecord{Kind: "dispatch", Dispatch: &entry}); err != nil {
		return err
	}
	s.dispatches[entry.ClientOrderID] = entry
	return nil
}

func (s *FileJournalStore) GetDispatch(clientOrderID string) (domain.DispatchJournalEntry, bool) {
	s.mu.RLock()
	defer s.mu.RUnlock()
	e, ok := s.dispatches[clientOrderID]
	return e, ok
}

func (s *FileJournalStore) ListDispatches() []domain.DispatchJournalEntry {
	s.mu.RLock()
	defer s.mu.RUnlock()
	out := make([]domain.DispatchJournalEntry, 0, len(s.dispatches))
	for _, e := range s.dispatches {
		out = append(out, e)
	}
	sort.Slice(out, func(i, j int) bool {
		return out[i].ClientOrderID < out[j].ClientOrderID
	})
	return out
}

func (s *FileJournalStore) DecisionCount() int {
	s.mu.RLock()
	defer s.mu.RUnlock()
	return len(s.decisions)
}
