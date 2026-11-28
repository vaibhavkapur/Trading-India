package oms

import (
	"context"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"errors"
)

type Leg struct {
	ID    string `json:"leg_id"`
	Order Spec   `json:"order"`
}
type BasketRequest struct {
	Version int    `json:"version"`
	ID      string `json:"basket_id"`
	Legs    []Leg  `json:"legs"`
}
type LegResult struct {
	ID      string `json:"leg_id"`
	OrderID string `json:"order_id,omitempty"`
	Error   Fault  `json:"error,omitempty"`
}
type Basket struct {
	Version int         `json:"version"`
	ID      string      `json:"basket_id"`
	Legs    []LegResult `json:"legs"`
}

func (r BasketRequest) validate() error {
	if r.Version != 1 || !identifier.MatchString(r.ID) || len(r.Legs) == 0 || len(r.Legs) > 16 {
		return Invalid
	}
	seen := map[string]bool{}
	for _, leg := range r.Legs {
		if !identifier.MatchString(leg.ID) || seen[leg.ID] {
			return Invalid
		}
		seen[leg.ID] = true
	}
	return nil
}
func (s *Store) Basket(ctx context.Context, id string) (Basket, error) {
	var b Basket
	var raw string
	e := s.db.QueryRowContext(ctx, "SELECT result_json FROM oms_baskets WHERE id=$1", id).Scan(&raw)
	if errors.Is(e, sql.ErrNoRows) {
		return b, Missing
	}
	if e != nil {
		return b, e
	}
	e = Decode([]byte(raw), &b)
	return b, e
}

// Only admission is transactional. Each accepted leg has its own outbox
// command, broker evidence, quantity and outcome.
func (s *Store) SubmitBasket(ctx context.Context, r BasketRequest) (Basket, error) {
	var result Basket
	if e := r.validate(); e != nil {
		return result, e
	}
	e := s.write(ctx, func(tx *sql.Tx) error {
		var request, resultJSON string
		raw := jsonText(r)
		e := tx.QueryRowContext(ctx, "SELECT request_json,result_json FROM oms_baskets WHERE id=$1", r.ID).Scan(&request, &resultJSON)
		if e == nil {
			if request != raw {
				return Conflict
			}
			return Decode([]byte(resultJSON), &result)
		}
		if !errors.Is(e, sql.ErrNoRows) {
			return e
		}
		result = Basket{Version: 1, ID: r.ID}
		for _, leg := range r.Legs {
			entry := LegResult{ID: leg.ID}
			if _, err := s.Catalog.newOrder(leg.Order, Day); err != nil {
				entry.Error = Code(err)
			} else {
				digest := sha256.Sum256([]byte(r.ID + "/" + leg.ID))
				entry.OrderID = "basket-" + hex.EncodeToString(digest[:16])
				c := Command{Version: 1, ID: entry.OrderID, OrderID: entry.OrderID, Action: "place", Order: &leg.Order}
				if _, err := s.submitTx(ctx, tx, c); err != nil {
					return err
				}
			}
			result.Legs = append(result.Legs, entry)
		}
		_, e = tx.ExecContext(ctx, "INSERT INTO oms_baskets VALUES($1,$2,$3)", r.ID, raw, jsonText(result))
		return e
	})
	return result, e
}
