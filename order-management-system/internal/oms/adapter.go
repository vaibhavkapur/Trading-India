package oms

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"time"
)

// SandboxReceipt wraps a synthetic Upstox v2 write response with OMS routing
// metadata. A returned broker ID alone says nothing about executed quantity.
type SandboxReceipt struct {
	Version   int       `json:"version"`
	ID        string    `json:"event_id"`
	OrderID   string    `json:"order_id"`
	RequestID string    `json:"request_id"`
	Source    string    `json:"source"`
	Observed  time.Time `json:"observed_at"`
	Response  struct {
		Status string `json:"status"`
		Data   struct {
			ID string `json:"order_id"`
		} `json:"data"`
	} `json:"response"`
}

func (r SandboxReceipt) validate() error {
	if r.Source != "upstox_sandbox_fixture" {
		return Denied
	}
	if r.Version != 1 || !identifier.MatchString(r.ID) || !identifier.MatchString(r.OrderID) || !identifier.MatchString(r.RequestID) || !identifier.MatchString(r.Response.Data.ID) || r.Response.Status != "success" || r.Observed.IsZero() {
		return Invalid
	}
	return nil
}
func (s *Store) AcceptReceipt(ctx context.Context, r SandboxReceipt) (Order, error) {
	if err := r.validate(); err != nil {
		return Order{}, err
	}
	r.Observed = r.Observed.UTC()
	var o Order
	e := s.write(ctx, func(tx *sql.Tx) error {
		var err error
		o, err = fetch(ctx, tx, r.OrderID)
		if err != nil {
			return err
		}
		dup, err := receipt(ctx, tx, "ack", o.ID, r.ID, r)
		if err != nil || dup {
			return err
		}
		entry := s.entry(o, r.Source)
		entry.Receipt = &r
		o, err = appendEntry(ctx, tx, o, entry)
		if err != nil {
			return err
		}
		_, err = tx.ExecContext(ctx, "UPDATE oms_outbox SET state='awaiting' WHERE oid=$1 AND id=$2", r.OrderID, r.RequestID)
		return err
	})
	return o, e
}
func fixtureAckID(request string) string {
	digest := sha256.Sum256([]byte(request))
	return "ack-" + hex.EncodeToString(digest[:16])
}
