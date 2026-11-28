package ws

import (
	"context"
	"encoding/json"
	"sync"
	"time"

	"trading-india/trading-terminal/internal/domain"
	"trading-india/trading-terminal/internal/observability"
)

const clientSendQueueSize = 32

// SnapshotProvider resolves a complete account-scoped snapshot for initial connect and reconnect.
type SnapshotProvider interface {
	GetSnapshot(ctx context.Context, accountID string) (domain.SnapshotPayload, error)
	Now() time.Time
}

type client struct {
	conn      *Conn
	accountID string
	send      chan domain.WSMessage
	mu        sync.RWMutex
}

func (cl *client) getAccount() string {
	cl.mu.RLock()
	defer cl.mu.RUnlock()
	return cl.accountID
}

func (cl *client) setAccount(id string) {
	cl.mu.Lock()
	defer cl.mu.Unlock()
	cl.accountID = id
}

type clientCommand struct {
	Type      string `json:"type"` // switch_account | request_snapshot | ping
	AccountID string `json:"account_id,omitempty"`
}

// Hub manages authenticated WebSocket subscribers with bounded queues and snapshot-on-reconnect.
type Hub struct {
	mu       sync.RWMutex
	clients  map[*client]struct{}
	provider SnapshotProvider
	metrics  *observability.Registry
}

func NewHub(provider SnapshotProvider, metrics *observability.Registry) *Hub {
	return &Hub{
		clients:  make(map[*client]struct{}),
		provider: provider,
		metrics:  metrics,
	}
}

// ServeConn registers a newly upgraded WebSocket connection, immediately pushes a snapshot,
// and serves read/write loops until disconnect.
func (h *Hub) ServeConn(ctx context.Context, conn *Conn, accountID string, reconnect bool) {
	cl := &client{
		conn:      conn,
		accountID: accountID,
		send:      make(chan domain.WSMessage, clientSendQueueSize),
	}

	h.mu.Lock()
	h.clients[cl] = struct{}{}
	h.mu.Unlock()
	h.metrics.RecordWSConnect(reconnect)

	defer func() {
		h.mu.Lock()
		delete(h.clients, cl)
		h.mu.Unlock()
		close(cl.send)
		_ = conn.Close()
		h.metrics.RecordWSDisconnect()
	}()

	// Writer goroutine.
	doneWrite := make(chan struct{})
	go func() {
		defer close(doneWrite)
		for msg := range cl.send {
			if err := conn.WriteJSON(msg); err != nil {
				return
			}
		}
	}()

	// Push full snapshot immediately on connect AND on reconnect.
	if err := h.pushSnapshot(ctx, cl, accountID); err != nil {
		return
	}

	// Reader loop handles switch_account, request_snapshot, and keepalive pings.
	for {
		raw, err := conn.ReadText(60 * time.Second)
		if err != nil {
			return
		}
		var cmd clientCommand
		if err := json.Unmarshal(raw, &cmd); err != nil {
			h.enqueue(cl, domain.WSMessage{
				SchemaVersion: domain.SchemaVersionV1,
				Type:          "error",
				SentAt:        h.provider.Now().Format(time.RFC3339),
				Payload:       domain.NewError(domain.ErrInvalidInput, "malformed websocket command"),
			})
			continue
		}
		switch cmd.Type {
		case "switch_account":
			if cmd.AccountID == "" {
				continue
			}
			cl.setAccount(cmd.AccountID)
			_ = h.pushSnapshot(ctx, cl, cmd.AccountID)
		case "request_snapshot":
			_ = h.pushSnapshot(ctx, cl, cl.getAccount())
		case "ping":
			h.enqueue(cl, domain.WSMessage{
				SchemaVersion: domain.SchemaVersionV1,
				Type:          "heartbeat",
				SentAt:        h.provider.Now().Format(time.RFC3339),
				AccountID:     cl.getAccount(),
				Payload:       map[string]string{"status": "ok"},
			})
		}
	}
}

func (h *Hub) pushSnapshot(ctx context.Context, cl *client, accountID string) error {
	snapCtx, cancel := context.WithTimeout(ctx, 3*time.Second)
	defer cancel()
	snap, err := h.provider.GetSnapshot(snapCtx, accountID)
	if err != nil {
		h.enqueue(cl, domain.WSMessage{
			SchemaVersion: domain.SchemaVersionV1,
			Type:          "error",
			SentAt:        h.provider.Now().Format(time.RFC3339),
			AccountID:     accountID,
			Payload:       domain.NewError(domain.ErrSourceUnavailable, err.Error()),
		})
		return err
	}
	h.metrics.RecordWSSnapshot()
	h.enqueue(cl, domain.WSMessage{
		SchemaVersion: domain.SchemaVersionV1,
		Type:          "snapshot",
		Sequence:      snap.Sequence,
		SentAt:        snap.GeneratedAt,
		AccountID:     accountID,
		Payload:       snap,
	})
	return nil
}

// Broadcast delivers an event to subscribed clients. Account-scoped events only go to matching accounts.
func (h *Hub) Broadcast(msg domain.WSMessage) {
	h.mu.RLock()
	defer h.mu.RUnlock()
	for cl := range h.clients {
		if msg.AccountID != "" && cl.getAccount() != msg.AccountID {
			continue
		}
		h.enqueue(cl, msg)
	}
}

func (h *Hub) enqueue(cl *client, msg domain.WSMessage) {
	select {
	case cl.send <- msg:
	default:
		// Bounded queue: drop oldest / skip to avoid stalling broadcast goroutine.
	}
}
