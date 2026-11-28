package store

import (
	"bufio"
	"context"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"sync"

	"trading-india/trading-terminal/internal/domain"
)

// TerminalStore persists risk previews, approval receipts, paper/sandbox blotter orders, and append-only audit logs.
type TerminalStore interface {
	SavePreview(ctx context.Context, p domain.RiskPreview) error
	GetPreview(ctx context.Context, previewID string) (domain.RiskPreview, error)
	SaveReceipt(ctx context.Context, r domain.ApprovalReceipt) error
	GetReceipt(ctx context.Context, receiptID string) (domain.ApprovalReceipt, error)
	MarkReceiptUsed(ctx context.Context, receiptID string) error
	SaveOrder(ctx context.Context, o domain.OrderBlotterEntry) error
	GetOrder(ctx context.Context, orderID string) (domain.OrderBlotterEntry, error)
	ListOrdersByAccount(ctx context.Context, accountID string) ([]domain.OrderBlotterEntry, error)
	AppendAudit(ctx context.Context, ev domain.AuditEvent) (domain.AuditEvent, error)
	ListAuditByAccount(ctx context.Context, accountID string) ([]domain.AuditEvent, error)
	Reset(ctx context.Context) error
	Close() error
}

// MemoryStore is a concurrency-safe in-memory TerminalStore for deterministic offline demos and tests.
type MemoryStore struct {
	mu       sync.RWMutex
	previews map[string]domain.RiskPreview
	receipts map[string]domain.ApprovalReceipt
	orders   map[string]domain.OrderBlotterEntry
	audits   []domain.AuditEvent
	auditSeq int64
}

func NewMemoryStore() *MemoryStore {
	return &MemoryStore{
		previews: make(map[string]domain.RiskPreview),
		receipts: make(map[string]domain.ApprovalReceipt),
		orders:   make(map[string]domain.OrderBlotterEntry),
	}
}

func (m *MemoryStore) SavePreview(ctx context.Context, p domain.RiskPreview) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.previews[p.PreviewID] = p
	return nil
}

func (m *MemoryStore) GetPreview(ctx context.Context, previewID string) (domain.RiskPreview, error) {
	if err := ctx.Err(); err != nil {
		return domain.RiskPreview{}, err
	}
	m.mu.RLock()
	defer m.mu.RUnlock()
	p, ok := m.previews[previewID]
	if !ok {
		return domain.RiskPreview{}, domain.NewFieldError(domain.ErrNotFound, "preview_id", "risk preview not found")
	}
	return p, nil
}

func (m *MemoryStore) SaveReceipt(ctx context.Context, r domain.ApprovalReceipt) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.receipts[r.ReceiptID] = r
	return nil
}

func (m *MemoryStore) GetReceipt(ctx context.Context, receiptID string) (domain.ApprovalReceipt, error) {
	if err := ctx.Err(); err != nil {
		return domain.ApprovalReceipt{}, err
	}
	m.mu.RLock()
	defer m.mu.RUnlock()
	r, ok := m.receipts[receiptID]
	if !ok {
		return domain.ApprovalReceipt{}, domain.NewFieldError(domain.ErrNotFound, "receipt_id", "approval receipt not found")
	}
	return r, nil
}

func (m *MemoryStore) MarkReceiptUsed(ctx context.Context, receiptID string) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	r, ok := m.receipts[receiptID]
	if !ok {
		return domain.NewFieldError(domain.ErrNotFound, "receipt_id", "approval receipt not found")
	}
	if r.Used {
		return domain.NewError(domain.ErrApprovalAlreadyUsed, "approval receipt has already been consumed")
	}
	r.Used = true
	m.receipts[receiptID] = r
	return nil
}

func (m *MemoryStore) SaveOrder(ctx context.Context, o domain.OrderBlotterEntry) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.orders[o.OrderID] = o
	return nil
}

func (m *MemoryStore) GetOrder(ctx context.Context, orderID string) (domain.OrderBlotterEntry, error) {
	if err := ctx.Err(); err != nil {
		return domain.OrderBlotterEntry{}, err
	}
	m.mu.RLock()
	defer m.mu.RUnlock()
	o, ok := m.orders[orderID]
	if !ok {
		return domain.OrderBlotterEntry{}, domain.NewFieldError(domain.ErrNotFound, "order_id", "order not found")
	}
	return o, nil
}

func (m *MemoryStore) ListOrdersByAccount(ctx context.Context, accountID string) ([]domain.OrderBlotterEntry, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	m.mu.RLock()
	defer m.mu.RUnlock()
	out := make([]domain.OrderBlotterEntry, 0)
	for _, o := range m.orders {
		if o.AccountID == accountID {
			out = append(out, o)
		}
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].CreatedAt == out[j].CreatedAt {
			return out[i].OrderID > out[j].OrderID
		}
		return out[i].CreatedAt > out[j].CreatedAt
	})
	return out, nil
}

func (m *MemoryStore) AppendAudit(ctx context.Context, ev domain.AuditEvent) (domain.AuditEvent, error) {
	if err := ctx.Err(); err != nil {
		return domain.AuditEvent{}, err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.auditSeq++
	ev.SchemaVersion = domain.SchemaVersionV1
	ev.Sequence = m.auditSeq
	m.audits = append(m.audits, ev)
	return ev, nil
}

func (m *MemoryStore) ListAuditByAccount(ctx context.Context, accountID string) ([]domain.AuditEvent, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}
	m.mu.RLock()
	defer m.mu.RUnlock()
	out := make([]domain.AuditEvent, 0)
	for i := len(m.audits) - 1; i >= 0; i-- {
		if accountID == "" || m.audits[i].AccountID == accountID {
			out = append(out, m.audits[i])
		}
	}
	return out, nil
}

func (m *MemoryStore) Reset(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.previews = make(map[string]domain.RiskPreview)
	m.receipts = make(map[string]domain.ApprovalReceipt)
	m.orders = make(map[string]domain.OrderBlotterEntry)
	m.audits = nil
	m.auditSeq = 0
	return nil
}

func (m *MemoryStore) Close() error { return nil }

// FileStore wraps MemoryStore with an append-only JSONL write-ahead log for durable local restarts.
type FileStore struct {
	mem  *MemoryStore
	path string
	mu   sync.Mutex
}

type walRecord struct {
	Kind string          `json:"kind"`
	Data json.RawMessage `json:"data"`
}

func NewFileStore(path string) (*FileStore, error) {
	fs := &FileStore{
		mem:  NewMemoryStore(),
		path: path,
	}
	if err := fs.replay(); err != nil {
		return nil, err
	}
	return fs, nil
}

func (f *FileStore) replay() error {
	fh, err := os.Open(f.path)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return fmt.Errorf("open store log: %w", err)
	}
	defer fh.Close()

	scanner := bufio.NewScanner(fh)
	scanner.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	ctx := context.Background()
	for scanner.Scan() {
		line := scanner.Bytes()
		if len(line) == 0 {
			continue
		}
		var rec walRecord
		if err := json.Unmarshal(line, &rec); err != nil {
			return fmt.Errorf("decode wal line: %w", err)
		}
		switch rec.Kind {
		case "preview":
			var p domain.RiskPreview
			if err := json.Unmarshal(rec.Data, &p); err != nil {
				return err
			}
			_ = f.mem.SavePreview(ctx, p)
		case "receipt":
			var r domain.ApprovalReceipt
			if err := json.Unmarshal(rec.Data, &r); err != nil {
				return err
			}
			_ = f.mem.SaveReceipt(ctx, r)
		case "receipt_used":
			var id string
			if err := json.Unmarshal(rec.Data, &id); err != nil {
				return err
			}
			_ = f.mem.MarkReceiptUsed(ctx, id)
		case "order":
			var o domain.OrderBlotterEntry
			if err := json.Unmarshal(rec.Data, &o); err != nil {
				return err
			}
			_ = f.mem.SaveOrder(ctx, o)
		case "audit":
			var ev domain.AuditEvent
			if err := json.Unmarshal(rec.Data, &ev); err != nil {
				return err
			}
			f.mem.mu.Lock()
			if ev.Sequence > f.mem.auditSeq {
				f.mem.auditSeq = ev.Sequence
			}
			f.mem.audits = append(f.mem.audits, ev)
			f.mem.mu.Unlock()
		}
	}
	return scanner.Err()
}

func (f *FileStore) appendWAL(kind string, payload interface{}) error {
	raw, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	line, err := json.Marshal(walRecord{Kind: kind, Data: raw})
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(f.path), 0o750); err != nil {
		return err
	}
	fh, err := os.OpenFile(f.path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	defer fh.Close()
	if _, err := fh.Write(append(line, '\n')); err != nil {
		return err
	}
	return fh.Sync()
}

func (f *FileStore) SavePreview(ctx context.Context, p domain.RiskPreview) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.appendWAL("preview", p); err != nil {
		return err
	}
	return f.mem.SavePreview(ctx, p)
}

func (f *FileStore) GetPreview(ctx context.Context, previewID string) (domain.RiskPreview, error) {
	return f.mem.GetPreview(ctx, previewID)
}

func (f *FileStore) SaveReceipt(ctx context.Context, r domain.ApprovalReceipt) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.appendWAL("receipt", r); err != nil {
		return err
	}
	return f.mem.SaveReceipt(ctx, r)
}

func (f *FileStore) GetReceipt(ctx context.Context, receiptID string) (domain.ApprovalReceipt, error) {
	return f.mem.GetReceipt(ctx, receiptID)
}

func (f *FileStore) MarkReceiptUsed(ctx context.Context, receiptID string) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.mem.MarkReceiptUsed(ctx, receiptID); err != nil {
		return err
	}
	return f.appendWAL("receipt_used", receiptID)
}

func (f *FileStore) SaveOrder(ctx context.Context, o domain.OrderBlotterEntry) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := f.appendWAL("order", o); err != nil {
		return err
	}
	return f.mem.SaveOrder(ctx, o)
}

func (f *FileStore) GetOrder(ctx context.Context, orderID string) (domain.OrderBlotterEntry, error) {
	return f.mem.GetOrder(ctx, orderID)
}

func (f *FileStore) ListOrdersByAccount(ctx context.Context, accountID string) ([]domain.OrderBlotterEntry, error) {
	return f.mem.ListOrdersByAccount(ctx, accountID)
}

func (f *FileStore) AppendAudit(ctx context.Context, ev domain.AuditEvent) (domain.AuditEvent, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	saved, err := f.mem.AppendAudit(ctx, ev)
	if err != nil {
		return domain.AuditEvent{}, err
	}
	if err := f.appendWAL("audit", saved); err != nil {
		return domain.AuditEvent{}, err
	}
	return saved, nil
}

func (f *FileStore) ListAuditByAccount(ctx context.Context, accountID string) ([]domain.AuditEvent, error) {
	return f.mem.ListAuditByAccount(ctx, accountID)
}

func (f *FileStore) Reset(ctx context.Context) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	if err := os.Remove(f.path); err != nil && !os.IsNotExist(err) {
		return err
	}
	return f.mem.Reset(ctx)
}

func (f *FileStore) Close() error { return nil }
