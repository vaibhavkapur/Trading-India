package coordinator

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

// Order is a workflow.orders row.
type Order struct {
	OrderID       string          `json:"order_id"`
	WorkspaceID   string          `json:"workspace_id"`
	AccountRef    string          `json:"account_ref"`
	ProposalID    string          `json:"proposal_id"`
	ApprovalID    string          `json:"approval_id"`
	CommandID     string          `json:"command_id"`
	ListingID     string          `json:"listing_id"`
	Broker        string          `json:"broker"`
	Side          string          `json:"side"`
	Quantity      int64           `json:"quantity"`
	LimitPaise    int64           `json:"limit_paise"`
	State         string          `json:"state"`
	Version       int             `json:"version"`
	Cumulative    int64           `json:"cumulative_quantity"`
	Remaining     int64           `json:"remaining_quantity"`
	Native        json.RawMessage `json:"native"`
	Reason        *string         `json:"reason"`
	CorrelationID string          `json:"correlation_id"`
	CreatedAt     time.Time       `json:"created_at"`
	UpdatedAt     time.Time       `json:"updated_at"`
	Simulated     bool            `json:"simulated"`
}

const orderCols = `order_id, workspace_id, account_ref, proposal_id, approval_id, command_id, listing_id, broker, side, quantity, limit_paise,
	state, version, cumulative_quantity, native, reason, correlation_id, created_at, updated_at`

func scanOrder(row pgx.Row) (*Order, error) {
	var o Order
	var native []byte
	err := row.Scan(&o.OrderID, &o.WorkspaceID, &o.AccountRef, &o.ProposalID, &o.ApprovalID, &o.CommandID, &o.ListingID, &o.Broker, &o.Side,
		&o.Quantity, &o.LimitPaise, &o.State, &o.Version, &o.Cumulative, &native, &o.Reason, &o.CorrelationID, &o.CreatedAt, &o.UpdatedAt)
	if err != nil {
		return nil, err
	}
	o.Native, o.Remaining, o.Simulated = native, o.Quantity-o.Cumulative, true
	return &o, nil
}

func (s *Service) lockOrder(ctx context.Context, tx pgx.Tx, id string) (*Order, error) {
	o, err := scanOrder(tx.QueryRow(ctx, "SELECT "+orderCols+" FROM workflow.orders WHERE order_id=$1 FOR UPDATE", id))
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, errNotFound
	}
	return o, err
}

// GetOrder returns an order in the caller's workspace with its lifecycle events and fills.
func (s *Service) GetOrder(ctx context.Context, p Principal, id string) (map[string]any, error) {
	o, err := scanOrder(s.DB.QueryRow(ctx, "SELECT "+orderCols+" FROM workflow.orders WHERE order_id=$1", id))
	if errors.Is(err, pgx.ErrNoRows) || (err == nil && o.WorkspaceID != p.WorkspaceID) {
		return nil, errNotFound
	}
	if err != nil {
		return nil, err
	}
	events, err := jsonRows(ctx, s.DB, "SELECT doc FROM workflow.order_events WHERE order_id=$1 ORDER BY version", id)
	if err != nil {
		return nil, err
	}
	fills, err := jsonRows(ctx, s.DB, "SELECT doc FROM workflow.fill_refs WHERE order_id=$1 ORDER BY executed_at, execution_id", id)
	if err != nil {
		return nil, err
	}
	var reservation any
	var raw []byte
	if err := s.DB.QueryRow(ctx, `SELECT to_jsonb(r) FROM workflow.reservations r WHERE order_id=$1`, id).Scan(&raw); err == nil {
		reservation = json.RawMessage(raw)
	}
	return map[string]any{"order": o, "events": events, "fills": fills, "reservation": reservation}, nil
}

// ListOrders returns the workspace's orders, newest first.
func (s *Service) ListOrders(ctx context.Context, p Principal) ([]*Order, error) {
	rows, err := s.DB.Query(ctx, "SELECT "+orderCols+" FROM workflow.orders WHERE workspace_id=$1 ORDER BY created_at DESC, order_id LIMIT 200", p.WorkspaceID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []*Order{}
	for rows.Next() {
		o, err := scanOrder(rows)
		if err != nil {
			return nil, err
		}
		out = append(out, o)
	}
	return out, rows.Err()
}

func jsonRows(ctx context.Context, q querier, sql string, args ...any) ([]json.RawMessage, error) {
	rows, err := q.Query(ctx, sql, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []json.RawMessage{}
	for rows.Next() {
		var raw []byte
		if err := rows.Scan(&raw); err != nil {
			return nil, err
		}
		out = append(out, raw)
	}
	return out, rows.Err()
}

// transitions is the canonical order state machine (plan section 7.1). A
// transition that is not listed is refused; no transition invents an
// acknowledgement or a fill.
var transitions = map[string][]string{
	"QUEUED":           {"SUBMITTED", "UNKNOWN", "REJECTED", "CANCELLED"},
	"UNKNOWN":          {"SUBMITTED", "PARTIALLY_FILLED", "FILLED", "REJECTED", "CANCELLED"},
	"SUBMITTED":        {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "REJECTED", "UNKNOWN"},
	"PARTIALLY_FILLED": {"PARTIALLY_FILLED", "FILLED", "CANCEL_PENDING", "UNKNOWN"},
	"CANCEL_PENDING":   {"CANCEL_PENDING", "FILLED", "CANCELLED", "UNKNOWN"},
}

var eventTypeFor = map[string]string{"QUEUED": "order.queued", "SUBMITTED": "order.submitted", "UNKNOWN": "order.unknown",
	"PARTIALLY_FILLED": "order.partially_filled", "FILLED": "order.filled", "REJECTED": "order.rejected",
	"CANCEL_PENDING": "order.cancel_pending", "CANCELLED": "order.cancelled"}

// IsTerminal reports whether no further transition is possible.
func IsTerminal(state string) bool {
	return state == "FILLED" || state == "REJECTED" || state == "CANCELLED"
}

// transition moves a locked order to a new state with optimistic versioning,
// appends the OrderEvent/v1 and emits the stream event.
func (s *Service) transition(ctx context.Context, tx pgx.Tx, o *Order, to, reason string, nativeState *string, evidence map[string]any, now time.Time) error {
	if o.State != "" {
		ok := false
		for _, t := range transitions[o.State] {
			ok = ok || t == to
		}
		if !ok {
			return fmt.Errorf("illegal order transition %s -> %s for %s", o.State, to, o.OrderID)
		}
	}
	prev := o.State
	expected := o.Version
	if prev == "" {
		expected = 0
		o.Version = 1
	} else {
		o.Version++
	}
	var reasonV any
	if reason != "" {
		reasonV = reason
		o.Reason = &reason
	}
	var prevV, ev any
	if prev != "" {
		prevV = prev
	}
	if evidence != nil {
		ev = evidence
	}
	doc := map[string]any{"schema_version": contracts.OrderEvent, "order_id": o.OrderID, "mode": string(s.Mode), "state": to, "previous_state": prevV,
		"version": o.Version, "expected_version": expected, "cumulative_quantity": o.Cumulative, "remaining_quantity": o.Quantity - o.Cumulative,
		"native_state": nativeState, "broker_evidence": ev, "reason": reasonV, "occurred_at": utc(now)}
	if err := contracts.ValidateValue(contracts.OrderEvent, doc); err != nil {
		return err
	}
	if prev != "" {
		tag, err := tx.Exec(ctx, `UPDATE workflow.orders SET state=$1, version=$2, cumulative_quantity=$3, reason=COALESCE($4, reason), native=$5, updated_at=$6
			WHERE order_id=$7 AND version=$8`, to, o.Version, o.Cumulative, o.Reason, o.Native, now, o.OrderID, expected)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			return fmt.Errorf("order %s changed concurrently (expected version %d)", o.OrderID, expected)
		}
	}
	o.State, o.Remaining, o.UpdatedAt = to, o.Quantity-o.Cumulative, now
	if _, err := tx.Exec(ctx, "INSERT INTO workflow.order_events (order_id, version, doc, occurred_at) VALUES ($1,$2,$3,$4)", o.OrderID, o.Version, doc, now); err != nil {
		return err
	}
	return s.emit(ctx, tx, o.WorkspaceID, eventTypeFor[to], o.CorrelationID, now, "coordinator", map[string]any{"order_id": o.OrderID, "state": to,
		"previous_state": prevV, "version": o.Version, "cumulative_quantity": o.Cumulative, "remaining_quantity": o.Quantity - o.Cumulative, "reason": reasonV})
}

// releaseReservation closes the order's reservation.
func (s *Service) releaseReservation(ctx context.Context, tx pgx.Tx, o *Order, reason string, now time.Time) error {
	tag, err := tx.Exec(ctx, `UPDATE workflow.reservations SET status='released', reserved_paise=0, reserved_units=0, exposure_paise=0, released_at=$2, release_reason=$3
		WHERE order_id=$1 AND status='open'`, o.OrderID, now, reason)
	if err != nil || tag.RowsAffected() == 0 {
		return err
	}
	return s.emit(ctx, tx, o.WorkspaceID, "reservation.released", o.CorrelationID, now, "coordinator", map[string]any{"order_id": o.OrderID, "reason": reason})
}

type submitted struct {
	Order   *Order          `json:"order"`
	Command json.RawMessage `json:"authorized_command"`
	Note    string          `json:"note"`
}

// HTTPStatus: 202 means durably queued, not filled and not acknowledged by anything external.
func (submitted) HTTPStatus() int { return 202 }

// Submit consumes an approval and durably queues exactly one paper order.
//
// Approval consumption, the cash/share reservation, the order row, the
// authorised command and the outbox job are written in one PostgreSQL
// transaction. The account's balance row is locked for that transaction, so
// concurrent submissions on one account are serialised and cannot overspend.
func (s *Service) Submit(ctx context.Context, p Principal, proposalID, approvalID, idemKey string) (json.RawMessage, int, error) {
	payload := map[string]any{"proposal_id": proposalID, "approval_id": approvalID, "submitter_id": p.UserID}
	return s.idempotent(ctx, p.WorkspaceID, "order", idemKey, payload, func() (any, error) {
		return s.submit(ctx, p, proposalID, approvalID, idemKey)
	})
}

func (s *Service) submit(ctx context.Context, p Principal, proposalID, approvalID, idemKey string) (*submitted, error) {
	var out *submitted
	var denied *APIError
	err := s.inTx(ctx, func(tx pgx.Tx) error {
		plat, err := s.platform(ctx, tx)
		if err != nil {
			return err
		}
		now := plat.VirtualNow
		var a struct {
			proposalID, termsHash, approver, workspace string
			doc                                        []byte
			expires                                    time.Time
			consumed                                   *time.Time
		}
		err = tx.QueryRow(ctx, `SELECT proposal_id, terms_hash, approver_id, workspace_id, doc, expires_at, consumed_at
			FROM workflow.approvals WHERE approval_id=$1 FOR UPDATE`, approvalID).Scan(&a.proposalID, &a.termsHash, &a.approver, &a.workspace, &a.doc, &a.expires, &a.consumed)
		if errors.Is(err, pgx.ErrNoRows) || (err == nil && a.workspace != p.WorkspaceID) {
			return errNotFound
		}
		if err != nil {
			return err
		}
		correlation := ""
		_ = tx.QueryRow(ctx, "SELECT correlation_id FROM workflow.proposals WHERE proposal_id=$1", a.proposalID).Scan(&correlation)
		deny := func(status int, code, msg string) error {
			denied = &APIError{Status: status, Code: code, Message: msg}
			return s.audit(ctx, tx, p.WorkspaceID, correlation, p.UserID, "order.submit", "denied", now,
				map[string]any{"proposal_id": proposalID, "approval_id": approvalID, "code": code})
		}
		switch {
		case a.proposalID != proposalID:
			return deny(409, "APPROVAL_FOR_OTHER_PROPOSAL", "this approval belongs to a different proposal; nothing was submitted")
		case a.approver != p.UserID || !p.Has("owner"):
			return deny(403, "NOT_OWNER", "only the owner who approved the proposal can submit it")
		case s.verify(a.doc) != nil:
			return deny(403, "APPROVAL_SIGNATURE_INVALID", "the approval receipt does not verify")
		case a.consumed != nil:
			return deny(409, "APPROVAL_CONSUMED", "this approval has already been used; an approval authorises exactly one order")
		case !now.Before(a.expires):
			return deny(409, "APPROVAL_EXPIRED", "the approval has expired; request a fresh preview and approval")
		case plat.KillSwitch:
			return deny(403, "KILL_SWITCH_ACTIVE", "the kill switch is active; no new risk can be submitted")
		}
		pr, err := s.loadProposal(ctx, tx, p.WorkspaceID, proposalID, now, true)
		if err != nil {
			return err
		}
		if pr.Status != "APPROVED" || pr.TermsHash == nil || *pr.TermsHash != a.termsHash {
			return deny(409, "PROPOSAL_NOT_APPROVED", "the proposal is "+pr.Status+"; it cannot be submitted")
		}
		var doc struct {
			Terms Terms `json:"terms"`
		}
		if err := json.Unmarshal(pr.Doc, &doc); err != nil {
			return err
		}
		terms := doc.Terms
		if h, err := canon.HashValue(terms); err != nil || h != a.termsHash {
			return deny(409, "TERMS_MISMATCH", "stored terms no longer match the approved hash")
		}
		if err := s.Mode.Check(terms.Mode); err != nil {
			return deny(403, "MODE_MISMATCH", err.Error())
		}
		// ---- deterministic re-evaluation of every mutable condition
		if terms.PolicyRevision != plat.PolicyRevision || terms.FeeScheduleRevision != plat.FeeRevision {
			return deny(409, "POLICY_CHANGED", "policy or fee schedule changed after approval; re-approval of a fresh preview is required")
		}
		var receipt struct {
			GrantID      string `json:"grant_id"`
			GrantVersion int    `json:"grant_version"`
		}
		_ = json.Unmarshal(a.doc, &receipt)
		g, why, err := s.activeGrant(ctx, tx, terms.AccountRef, p.WorkspaceID, "orders.paper", now)
		if err != nil {
			return err
		}
		if why != "" || g.ID != receipt.GrantID || g.Version != receipt.GrantVersion {
			if why == "" {
				why = "the grant changed after approval"
			}
			return deny(403, "GRANT_INVALID", why+"; re-approval is required")
		}
		quotes, err := s.Quotes(ctx, tx, terms.ListingID)
		if err != nil {
			return err
		}
		rq, found := quoteFor(quotes, terms.Broker)
		if reasons := s.checkQuote(rq, found, terms, now); len(reasons) > 0 {
			return deny(409, "MARKET_CHANGED", "the market moved outside the approved conditions: "+reasons[0])
		}
		lr, err := s.checkLocalRisk(ctx, tx, terms, now, true)
		if err != nil {
			return err
		}
		if len(lr.Reasons) > 0 {
			return deny(422, "RISK_DENIED", lr.Reasons[0])
		}
		// Shared order-rate gate (scenario time). The windows apply per account and, with the same numbers, to the owner
		// across all of their accounts and brokers, so spreading orders over accounts does not raise the limit.
		if why, err := s.rateGate(ctx, tx, terms.AccountRef, g.OwnerID, now); err != nil {
			return err
		} else if why != "" {
			return deny(429, "RATE_LIMITED", why)
		}

		// ---- atomic: order + reservation + authorised command + outbox + approval consumption
		o := &Order{OrderID: newID("ord"), WorkspaceID: p.WorkspaceID, AccountRef: terms.AccountRef, ProposalID: proposalID, ApprovalID: approvalID,
			CommandID: newID("cmd"), ListingID: terms.ListingID, Broker: terms.Broker, Side: terms.Side, Quantity: terms.Quantity,
			LimitPaise: terms.LimitPaise, Native: json.RawMessage(`{}`), CorrelationID: pr.CorrelationID, CreatedAt: now, Simulated: true}
		reservationID := newID("rsv")
		command := map[string]any{"schema_version": contracts.AuthorizedCommand, "command_id": o.CommandID, "proposal_id": proposalID,
			"terms_hash": a.termsHash, "approval_id": approvalID, "reservation_id": reservationID, "idempotency_key": idemKey,
			"payload_hash": a.termsHash, "mode": string(s.Mode), "deadline": utc(now.Add(s.Cfg.CommandTTL)), "issuer": "coordinator"}
		sig, err := s.sign(command)
		if err != nil {
			return err
		}
		command["signature"] = sig
		if err := contracts.ValidateValue(contracts.AuthorizedCommand, command); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, `INSERT INTO workflow.orders (order_id, workspace_id, account_ref, mode, proposal_id, approval_id, command_id, command,
			listing_id, broker, side, quantity, limit_paise, state, correlation_id, created_at, updated_at)
			VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,'QUEUED',$14,$15,$15)`, o.OrderID, o.WorkspaceID, o.AccountRef, string(s.Mode), proposalID,
			approvalID, o.CommandID, command, o.ListingID, o.Broker, o.Side, o.Quantity, o.LimitPaise, o.CorrelationID, now); err != nil {
			return err
		}
		kind, units := "cash", int64(0)
		var listing any
		if terms.Side == "SELL" {
			kind, units, listing = "shares", terms.Quantity, terms.ListingID
		}
		if _, err := tx.Exec(ctx, `INSERT INTO workflow.reservations (reservation_id, order_id, account_ref, kind, listing_id, reserved_paise, reserved_units, exposure_paise, status, created_at)
			VALUES ($1,$2,$3,$4,$5,$6,$7,$8,'open',$9)`, reservationID, o.OrderID, o.AccountRef, kind, listing, lr.ReservePaise, units, lr.ExposurePaise, now); err != nil {
			return err
		}
		if _, err := tx.Exec(ctx, "INSERT INTO workflow.outbox (order_id, kind, payload, state) VALUES ($1,'dispatch',$2,'pending')", o.OrderID,
			map[string]any{"command_id": o.CommandID}); err != nil {
			return err
		}
		tag, err := tx.Exec(ctx, "UPDATE workflow.approvals SET consumed_at=$1, consumed_by=$2 WHERE approval_id=$3 AND consumed_at IS NULL", now, o.CommandID, approvalID)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			return errors.New("approval was consumed concurrently")
		}
		if _, err := tx.Exec(ctx, "UPDATE workflow.proposals SET status='CONSUMED', doc = jsonb_set(doc, '{status}', '\"CONSUMED\"') WHERE proposal_id=$1", proposalID); err != nil {
			return err
		}
		if err := s.transition(ctx, tx, o, "QUEUED", "", nil, nil, now); err != nil {
			return err
		}
		if err := s.emit(ctx, tx, p.WorkspaceID, "reservation.created", o.CorrelationID, now, "coordinator", map[string]any{"order_id": o.OrderID,
			"reservation_id": reservationID, "kind": kind, "reserved_paise": lr.ReservePaise, "reserved_units": units}); err != nil {
			return err
		}
		cmdRaw, _ := json.Marshal(command)
		out = &submitted{Order: o, Command: cmdRaw, Note: "Accepted into the durable queue. This is not a fill and not an external acknowledgement."}
		return s.audit(ctx, tx, p.WorkspaceID, o.CorrelationID, p.UserID, "order.submit", "ok", now, map[string]any{"order_id": o.OrderID,
			"command_id": o.CommandID, "approval_id": approvalID, "reservation_id": reservationID, "reserved_paise": lr.ReservePaise, "reserved_units": units})
	})
	if err != nil {
		return nil, err
	}
	if denied != nil {
		return nil, denied
	}
	return out, nil
}

type cancelAccepted struct {
	Order *Order `json:"order"`
	Note  string `json:"note"`
}

func (cancelAccepted) HTTPStatus() int { return 202 }

// Cancel requests cancellation of the unfilled remainder. An order that has
// not been dispatched yet is cancelled immediately; a working order moves to
// CANCEL_PENDING and is closed only on evidence from the matcher, so a fill
// that races the cancel is preserved.
func (s *Service) Cancel(ctx context.Context, p Principal, orderID, idemKey string) (json.RawMessage, int, error) {
	return s.idempotent(ctx, p.WorkspaceID, "cancel", idemKey, map[string]any{"order_id": orderID}, func() (any, error) {
		var out *cancelAccepted
		var denied *APIError
		err := s.inTx(ctx, func(tx pgx.Tx) error {
			now, err := s.platformNow(ctx, tx)
			if err != nil {
				return err
			}
			o, err := s.lockOrder(ctx, tx, orderID)
			if err != nil {
				return err
			}
			if o.WorkspaceID != p.WorkspaceID {
				return errNotFound
			}
			if !p.Has("owner") && !p.Has("operator") {
				denied = apiErr(403, "FORBIDDEN", "only an owner or operator can cancel an order")
				return nil
			}
			switch o.State {
			case "QUEUED":
				// Not dispatched: close the dispatch job in the same transaction so it can never run.
				tag, err := tx.Exec(ctx, "UPDATE workflow.outbox SET state='done', last_error='cancelled before dispatch', updated_at=now() WHERE order_id=$1 AND kind='dispatch' AND state IN ('pending','blocked')", orderID)
				if err != nil {
					return err
				}
				if tag.RowsAffected() != 1 {
					denied = apiErr(409, "DISPATCH_IN_PROGRESS", "the order is being dispatched; retry the cancel once it is working")
					return nil
				}
				if err := s.transition(ctx, tx, o, "CANCELLED", "cancelled before dispatch", nil, nil, now); err != nil {
					return err
				}
				if err := s.releaseReservation(ctx, tx, o, "cancelled before dispatch", now); err != nil {
					return err
				}
			case "SUBMITTED", "PARTIALLY_FILLED":
				if err := s.transition(ctx, tx, o, "CANCEL_PENDING", "cancel requested by "+p.UserID, nil, nil, now); err != nil {
					return err
				}
				if _, err := tx.Exec(ctx, "INSERT INTO workflow.outbox (order_id, kind, payload, state) VALUES ($1,'cancel',$2,'pending')", orderID,
					map[string]any{"requested_by": p.UserID}); err != nil {
					return err
				}
			case "UNKNOWN":
				denied = apiErr(409, "ORDER_UNKNOWN", "the order's outcome is unknown and under reconciliation; it cannot be cancelled until its state is established")
				return nil
			default:
				denied = apiErr(409, "NOT_CANCELLABLE", "order is %s", o.State)
				return nil
			}
			out = &cancelAccepted{Order: o, Note: "Cancel accepted. Confirmed fills are kept; the remainder closes on evidence from the matcher."}
			return s.audit(ctx, tx, p.WorkspaceID, o.CorrelationID, p.UserID, "order.cancel", "ok", now, map[string]any{"order_id": orderID, "state": o.State})
		})
		if err != nil {
			return nil, err
		}
		if denied != nil {
			return nil, denied
		}
		return out, nil
	})
}

// ReplaceRequest is a cancel-and-replace amendment: new terms for what a closed order left unfilled.
type ReplaceRequest struct {
	ExpectedVersion int   `json:"expected_version"`
	LimitPaise      int64 `json:"limit_paise"`
	Quantity        int64 `json:"quantity"` // 0 means the unfilled remainder
}

// Replace creates a replacement proposal for a closed order. The flagship does not modify a working order in place:
// the owner cancels it, waits for the matcher's evidence to close it, and then states the changed terms here. The
// replacement goes through the whole preview pipeline and needs its own approval of its own terms hash; nothing from
// the old approval carries over. The caller must name the order version it saw, so a fill or state change it has not
// seen refuses the replacement instead of silently changing its size.
func (s *Service) Replace(ctx context.Context, p Principal, orderID string, req ReplaceRequest) (*Proposal, error) {
	if !p.Has("owner") {
		return nil, apiErr(403, "FORBIDDEN", "only the account owner can replace an order")
	}
	if req.LimitPaise <= 0 || req.Quantity < 0 || req.ExpectedVersion <= 0 {
		return nil, apiErr(400, "INVALID_INPUT", "expected_version and a positive limit_paise are required; quantity, if given, must be positive")
	}
	o, err := scanOrder(s.DB.QueryRow(ctx, "SELECT "+orderCols+" FROM workflow.orders WHERE order_id=$1", orderID))
	if errors.Is(err, pgx.ErrNoRows) || (err == nil && o.WorkspaceID != p.WorkspaceID) {
		return nil, errNotFound
	}
	if err != nil {
		return nil, err
	}
	now, err := s.platformNow(ctx, s.DB)
	if err != nil {
		return nil, err
	}
	deny := func(status int, code, format string, a ...any) (*Proposal, error) {
		e := apiErr(status, code, format, a...)
		_ = s.inTx(ctx, func(tx pgx.Tx) error {
			return s.audit(ctx, tx, p.WorkspaceID, o.CorrelationID, p.UserID, "order.replace", "denied", now, map[string]any{"order_id": orderID, "code": code})
		})
		return nil, e
	}
	switch {
	case o.Version != req.ExpectedVersion:
		return deny(409, "VERSION_CONFLICT", "the order is at version %d (%s), not %d; reload it before replacing", o.Version, o.State, req.ExpectedVersion)
	case o.State == "UNKNOWN":
		return deny(409, "ORDER_UNKNOWN", "the order's outcome is unknown and under reconciliation; it cannot be replaced until its state is established")
	case !IsTerminal(o.State):
		return deny(409, "ORDER_NOT_TERMINAL", "order is %s; cancel it and wait for its final state before replacing it", o.State)
	case o.Remaining <= 0:
		return deny(409, "NOTHING_TO_REPLACE", "the order is completely filled")
	}
	// A stale replacement whose deadline has passed is expired here, so it does not block a new one.
	var live []string
	rows, err := s.DB.Query(ctx, "SELECT proposal_id FROM workflow.proposals WHERE replaces_order_id=$1 AND status IN ('AWAITING_APPROVAL','APPROVED')", orderID)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, err
		}
		live = append(live, id)
	}
	rows.Close()
	for _, id := range live {
		if err := s.inTx(ctx, func(tx pgx.Tx) error {
			_, err := s.loadProposal(ctx, tx, p.WorkspaceID, id, now, true)
			return err
		}); err != nil {
			return nil, err
		}
	}
	qty := req.Quantity
	if qty == 0 {
		qty = o.Remaining
	}
	pr, err := s.Preview(ctx, p, PreviewRequest{AccountRef: o.AccountRef, ListingID: o.ListingID, Side: o.Side, Quantity: qty, OrderType: "LIMIT",
		Product: "DELIVERY", TIF: "DAY", LimitPaise: req.LimitPaise, ReplacesOrderID: orderID})
	outcome := "ok"
	if err != nil {
		outcome = "denied"
	}
	detail := map[string]any{"order_id": orderID, "order_version": o.Version, "remaining_quantity": o.Remaining, "quantity": qty, "limit_paise": req.LimitPaise}
	if pr != nil {
		detail["proposal_id"] = pr.ProposalID
	}
	if aerr := s.inTx(ctx, func(tx pgx.Tx) error {
		return s.audit(ctx, tx, p.WorkspaceID, o.CorrelationID, p.UserID, "order.replace", outcome, now, detail)
	}); aerr != nil {
		return nil, aerr
	}
	return pr, err
}

// rateGate enforces the fixture order-rate windows inside the submit transaction. The caller holds the account row lock;
// the owner-wide count is additionally serialised with an advisory lock so two accounts of one owner cannot race past it.
func (s *Service) rateGate(ctx context.Context, tx pgx.Tx, accountRef, ownerID string, now time.Time) (string, error) {
	rl := s.Sc.Policy.RateLimits
	if rl.OrdersPerSecond <= 0 && rl.OrdersPerMinute <= 0 {
		return "", nil
	}
	if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(hashtext('iatp:rate:' || $1))", ownerID); err != nil {
		return "", err
	}
	var acctSec, acctMin, ownerSec, ownerMin int64
	err := tx.QueryRow(ctx, `SELECT
			count(*) FILTER (WHERE o.account_ref = $1 AND o.created_at > $3::timestamptz - interval '1 second'),
			count(*) FILTER (WHERE o.account_ref = $1 AND o.created_at > $3::timestamptz - interval '1 minute'),
			count(*) FILTER (WHERE o.created_at > $3::timestamptz - interval '1 second'),
			count(*) FILTER (WHERE o.created_at > $3::timestamptz - interval '1 minute')
		FROM workflow.orders o JOIN workflow.proposals p USING (proposal_id) WHERE p.owner_id = $2`, accountRef, ownerID, now).Scan(&acctSec, &acctMin, &ownerSec, &ownerMin)
	if err != nil {
		return "", err
	}
	switch {
	case rl.OrdersPerSecond > 0 && acctSec >= rl.OrdersPerSecond:
		return fmt.Sprintf("order rate for this account reached %d per second (%s)", rl.OrdersPerSecond, rl.Revision), nil
	case rl.OrdersPerMinute > 0 && acctMin >= rl.OrdersPerMinute:
		return fmt.Sprintf("order rate for this account reached %d per minute (%s)", rl.OrdersPerMinute, rl.Revision), nil
	case rl.OrdersPerSecond > 0 && ownerSec >= rl.OrdersPerSecond:
		return fmt.Sprintf("order rate across all of this owner's accounts reached %d per second; using another account or broker does not raise it (%s)", rl.OrdersPerSecond, rl.Revision), nil
	case rl.OrdersPerMinute > 0 && ownerMin >= rl.OrdersPerMinute:
		return fmt.Sprintf("order rate across all of this owner's accounts reached %d per minute; using another account or broker does not raise it (%s)", rl.OrdersPerMinute, rl.Revision), nil
	}
	return "", nil
}

func (s *Service) platformNow(ctx context.Context, q querier) (time.Time, error) {
	p, err := s.platform(ctx, q)
	return p.VirtualNow, err
}
