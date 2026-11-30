package coordinator

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/adapter"
)

// The single paper execution path:
//
//	outbox job -> OMS (lifecycle journal) -> gateway (dispatch receipt) -> paper matcher (the only fill and ledger authority)
//
// Delivery is at-least-once with idempotent receivers; nothing here claims
// exactly-once network delivery. The dispatch intent is committed before any
// side effect, jobs are claimed under a fenced lease, and an uncertain outcome
// is resolved from the matcher's evidence, never by a blind resend.

type job struct {
	ID       int64
	OrderID  string
	Kind     string
	Payload  json.RawMessage
	State    string
	Epoch    int64
	Attempts int
	resumed  bool // claimed from an expired 'dispatching' lease: outcome of the earlier attempt is unknown
}

// claim takes one ready job under a fenced lease and commits the claim before
// any side effect runs.
func (s *Service) claim(ctx context.Context) (*job, error) {
	var j *job
	err := s.inTx(ctx, func(tx pgx.Tx) error {
		row := tx.QueryRow(ctx, `SELECT job_id, order_id, kind, payload, state, lease_epoch, attempts FROM workflow.outbox
			WHERE state = 'pending' OR (state = 'dispatching' AND lease_until < now())
			ORDER BY job_id LIMIT 1 FOR UPDATE SKIP LOCKED`)
		var x job
		if err := row.Scan(&x.ID, &x.OrderID, &x.Kind, &x.Payload, &x.State, &x.Epoch, &x.Attempts); err != nil {
			if errors.Is(err, pgx.ErrNoRows) {
				return nil
			}
			return err
		}
		x.resumed = x.State == "dispatching"
		x.Epoch++
		if _, err := tx.Exec(ctx, `UPDATE workflow.outbox SET state='dispatching', lease_owner=$1, lease_epoch=$2, lease_until=now() + $3::interval,
			attempts=attempts+1, updated_at=now() WHERE job_id=$4`, s.Cfg.WorkerID, x.Epoch, fmt.Sprintf("%d milliseconds", s.Cfg.LeaseTTL.Milliseconds()), x.ID); err != nil {
			return err
		}
		j = &x
		return nil
	})
	return j, err
}

// finish closes a job, but only if this worker still holds the lease epoch it
// claimed. A worker that lost its lease cannot overwrite a newer owner's result.
func (s *Service) finish(ctx context.Context, tx pgx.Tx, j *job, state, lastErr string) error {
	tag, err := tx.Exec(ctx, `UPDATE workflow.outbox SET state=$1, last_error=NULLIF($2,''), lease_owner=NULL, lease_until=NULL, updated_at=now()
		WHERE job_id=$3 AND lease_epoch=$4 AND lease_owner=$5`, state, lastErr, j.ID, j.Epoch, s.Cfg.WorkerID)
	if err != nil {
		return err
	}
	if tag.RowsAffected() != 1 {
		return fmt.Errorf("outbox job %d: lease epoch %d is no longer held by %s (fenced)", j.ID, j.Epoch, s.Cfg.WorkerID)
	}
	return nil
}

// RunOutboxOnce claims and processes at most one job. It reports whether a job was processed.
func (s *Service) RunOutboxOnce(ctx context.Context) (bool, error) {
	j, err := s.claim(ctx)
	if err != nil || j == nil {
		return false, err
	}
	switch j.Kind {
	case "dispatch":
		err = s.runDispatch(ctx, j)
	case "cancel":
		err = s.runCancel(ctx, j)
	case "evidence":
		err = s.runEvidence(ctx, j)
	default:
		err = fmt.Errorf("unknown outbox job kind %q", j.Kind)
	}
	return true, err
}

// DrainOutbox processes jobs until none is ready.
func (s *Service) DrainOutbox(ctx context.Context) (int, error) {
	n := 0
	for {
		did, err := s.RunOutboxOnce(ctx)
		if err != nil {
			return n, err
		}
		if !did {
			return n, nil
		}
		n++
	}
}

// definitive reports whether an adapter error proves the native side did not act.
func definitive(err error) bool {
	switch adapter.Code(err) {
	case "INVALID_INPUT", "UNSUPPORTED", "DENIED", "CONFLICT", "NOT_FOUND", "STALE", "AMBIGUOUS", "NOT_BUILT":
		return true
	}
	return false
}

func setNative(o *Order, key string, v any) {
	m := map[string]any{}
	_ = json.Unmarshal(o.Native, &m)
	m[key] = v
	o.Native, _ = json.Marshal(m)
}

func nativeString(o *Order, component, field string) string {
	var m map[string]map[string]any
	_ = json.Unmarshal(o.Native, &m)
	v, _ := m[component][field].(string)
	return v
}

func (s *Service) runDispatch(ctx context.Context, j *job) error {
	// ---- dispatch-time rechecks, in a short transaction
	var o *Order
	var blocked, rejected string
	var now time.Time
	err := s.inTx(ctx, func(tx pgx.Tx) error {
		plat, err := s.platform(ctx, tx)
		if err != nil {
			return err
		}
		now = plat.VirtualNow
		if o, err = s.lockOrder(ctx, tx, j.OrderID); err != nil {
			return err
		}
		if o.State != "QUEUED" && o.State != "UNKNOWN" {
			return s.finish(ctx, tx, j, "done", "order already "+o.State)
		}
		var cmd []byte
		if err := tx.QueryRow(ctx, "SELECT command FROM workflow.orders WHERE order_id=$1", o.OrderID).Scan(&cmd); err != nil {
			return err
		}
		var c struct {
			Mode     string    `json:"mode"`
			Deadline time.Time `json:"deadline"`
		}
		_ = json.Unmarshal(cmd, &c)
		switch {
		case s.verify(cmd) != nil:
			rejected = "authorised command signature does not verify"
		case s.Mode.Check(c.Mode) != nil:
			rejected = "authorised command belongs to another mode"
		case !now.Before(c.Deadline):
			rejected = "authorised command deadline passed before dispatch; re-approval is required"
		case plat.KillSwitch:
			blocked = "kill switch active"
		default:
			if _, why, err := s.activeGrant(ctx, tx, o.AccountRef, o.WorkspaceID, "orders.paper", now); err != nil {
				return err
			} else if why != "" {
				rejected = why + "; re-approval is required"
			}
		}
		if j.resumed && rejected == "" && blocked == "" {
			// A previous worker claimed this job and never recorded a result. The side effect may have happened.
			if o.State == "QUEUED" {
				if err := s.transition(ctx, tx, o, "UNKNOWN", "dispatch outcome unknown after a worker restart", nil, nil, now); err != nil {
					return err
				}
			}
			return s.finish(ctx, tx, j, "uncertain", "resumed from an expired dispatch lease")
		}
		if blocked != "" {
			// No new risk is dispatched; the order stays QUEUED and is not marked cancelled.
			return s.finish(ctx, tx, j, "blocked", blocked)
		}
		if rejected != "" {
			if err := s.transition(ctx, tx, o, "REJECTED", rejected, nil, nil, now); err != nil {
				return err
			}
			if err := s.releaseReservation(ctx, tx, o, rejected, now); err != nil {
				return err
			}
			return s.finish(ctx, tx, j, "done", rejected)
		}
		return nil
	})
	if err != nil || blocked != "" || rejected != "" || j.resumed || (o.State != "QUEUED" && o.State != "UNKNOWN") {
		return err
	}

	// ---- side effects (the claim above is already committed as state 'dispatching')
	fail := func(stage string, cause error) error {
		return s.inTx(ctx, func(tx pgx.Tx) error {
			lo, err := s.lockOrder(ctx, tx, o.OrderID)
			if err != nil {
				return err
			}
			lo.Native = o.Native
			if definitive(cause) {
				reason := stage + " definitively refused the order: " + cause.Error()
				if err := s.transition(ctx, tx, lo, "REJECTED", reason, nil, nil, now); err != nil {
					return err
				}
				if err := s.releaseReservation(ctx, tx, lo, "rejected at "+stage, now); err != nil {
					return err
				}
				return s.finish(ctx, tx, j, "done", reason)
			}
			// Timeout or transport failure after a possible dispatch: unknown. The reservation is kept.
			if lo.State != "UNKNOWN" {
				if err := s.transition(ctx, tx, lo, "UNKNOWN", stage+" outcome unknown: "+cause.Error(), nil, nil, now); err != nil {
					return err
				}
			}
			return s.finish(ctx, tx, j, "uncertain", cause.Error())
		})
	}

	var oms struct {
		Order map[string]any `json:"order"`
		Event struct {
			State       string  `json:"state"`
			NativeState *string `json:"native_state"`
		} `json:"event"`
	}
	omsEv, err := s.Ad.Call(ctx, cOMS, "place", map[string]any{"order_id": o.OrderID, "request_id": o.CommandID, "listing_id": o.ListingID,
		"broker": o.Broker, "side": o.Side, "quantity": o.Quantity, "limit_paise": o.LimitPaise}, &oms)
	if err != nil {
		return fail("order-management-system", err)
	}
	setNative(o, "oms", map[string]any{"request_id": o.CommandID, "native_state": oms.Event.NativeState, "evidence": evidenceRef(omsEv)})

	var gw struct {
		OrderID       string `json:"order_id"`
		BrokerOrderID string `json:"broker_order_id"`
		State         string `json:"state"`
	}
	gwEv, err := s.Ad.Call(ctx, cGateway, "dispatch", map[string]any{"client_id": o.CommandID, "listing_id": o.ListingID, "broker": o.Broker,
		"side": o.Side, "quantity": o.Quantity, "limit_paise": o.LimitPaise}, &gw)
	if err != nil {
		if definitive(err) {
			s.compensate(ctx, o, "gateway refused dispatch")
		}
		return fail("multi-broker-trading-gateway", err)
	}
	setNative(o, "gateway", map[string]any{"order_id": gw.OrderID, "broker_order_id": gw.BrokerOrderID, "state": gw.State, "evidence": evidenceRef(gwEv)})

	var paper struct {
		PaperOrderID string `json:"paper_order_id"`
		Status       string `json:"status"`
	}
	paperEv, err := s.Ad.Call(ctx, cPaper, "submit", map[string]any{"client_order_id": o.OrderID, "account_ref": o.AccountRef, "listing_id": o.ListingID,
		"side": o.Side, "quantity": o.Quantity, "limit_paise": o.LimitPaise, "as_of": utc(now)}, &paper)
	if err != nil {
		if definitive(err) {
			s.compensate(ctx, o, "paper matcher refused the order")
		}
		return fail("paper-trading-platform", err)
	}
	setNative(o, "paper", map[string]any{"paper_order_id": paper.PaperOrderID, "status": paper.Status, "evidence": evidenceRef(paperEv)})

	return s.inTx(ctx, func(tx pgx.Tx) error {
		lo, err := s.lockOrder(ctx, tx, o.OrderID)
		if err != nil {
			return err
		}
		lo.Native = o.Native
		if err := s.finish(ctx, tx, j, "done", ""); err != nil {
			return err
		}
		native := "paper:" + paper.Status
		return s.transition(ctx, tx, lo, "SUBMITTED", "", &native, evidenceRef(paperEv), now)
	})
}

// compensate closes the lifecycle records of an order the matcher never accepted.
// Best effort: failures are logged and surface through OMS/gateway reconciliation.
func (s *Service) compensate(ctx context.Context, o *Order, why string) {
	if _, err := s.Ad.Call(ctx, cOMS, "cancel", map[string]any{"order_id": o.OrderID, "request_id": o.CommandID + "-void", "expected_version": 0, "reason": why}, nil); err != nil {
		s.Log.Warn("compensating OMS cancel failed", "order_id", o.OrderID, "err", err)
	}
	if gid := nativeString(o, "gateway", "order_id"); gid != "" {
		if _, err := s.Ad.Call(ctx, cGateway, "cancel", map[string]any{"client_id": o.CommandID + "-void", "order_id": gid}, nil); err != nil {
			s.Log.Warn("compensating gateway cancel failed", "order_id", o.OrderID, "err", err)
		}
	}
}

// ---------------------------------------------------------------- matcher state, fills and ledger

type paperFill struct {
	ExecutionID   string      `json:"execution_id"`
	ClientOrderID string      `json:"client_order_id"`
	PaperOrderID  string      `json:"paper_order_id"`
	ListingID     string      `json:"listing_id"`
	AccountRef    string      `json:"account_ref"`
	Side          string      `json:"side"`
	Quantity      json.Number `json:"quantity"`
	PricePaise    json.Number `json:"price_paise"`
	ExecutedAt    string      `json:"executed_at"`
}

type paperState struct {
	Accounts []struct {
		AccountRef    string      `json:"account_ref"`
		CashPaise     json.Number `json:"cash_paise"`
		ReservedPaise json.Number `json:"reserved_paise"`
	} `json:"accounts"`
	Positions []struct {
		AccountRef string       `json:"account_ref"`
		ListingID  string       `json:"listing_id"`
		Quantity   json.Number  `json:"quantity"`
		Reserved   *json.Number `json:"reserved_quantity"`
	} `json:"positions"`
	LedgerEntries []json.RawMessage `json:"ledger_entries"`
	Orders        []struct {
		ClientOrderID string       `json:"client_order_id"`
		PaperOrderID  string       `json:"paper_order_id"`
		Status        string       `json:"status"`
		Filled        *json.Number `json:"filled_quantity"`
	} `json:"orders"`
	Fills []paperFill `json:"fills"`
}

func (s *Service) readPaperState(ctx context.Context) (*paperState, adapter.Evidence, error) {
	var st paperState
	ev, err := s.Ad.Call(ctx, cPaper, "state", map[string]any{}, &st)
	return &st, ev, err
}

// offerQuoteToMatcher forwards a quote to the paper matcher when an open order
// is routed to that source and listing, then applies any resulting fills.
func (s *Service) offerQuoteToMatcher(ctx context.Context, ev marketEvent, received time.Time) (int, error) {
	if ev.Payload.BidPaise == nil || ev.Payload.AskPaise == nil {
		return 0, nil // a one-sided quote cannot price a fill
	}
	var open int
	if err := s.DB.QueryRow(ctx, `SELECT count(*) FROM workflow.orders WHERE listing_id=$1 AND broker=$2 AND state IN ('SUBMITTED','PARTIALLY_FILLED','CANCEL_PENDING')`,
		ev.Payload.ListingID, *ev.Source.Broker).Scan(&open); err != nil || open == 0 {
		return 0, err
	}
	var res struct {
		Fills []paperFill `json:"fills"`
		Stale bool        `json:"stale"`
	}
	observed := utc(received)
	if ev.OccurredAt != nil {
		observed = *ev.OccurredAt // the matcher's stale guard needs the source time, not the receive time
	}
	if _, err := s.Ad.Call(ctx, cPaper, "quote", map[string]any{"as_of": utc(received), "observed_at": observed, "received_at": utc(received), "quote_id": ev.EventID, "listing_id": ev.Payload.ListingID,
		"source": *ev.Source.Broker, "bid_paise": optInt(ev.Payload.BidPaise), "ask_paise": optInt(ev.Payload.AskPaise),
		"bid_qty": optInt(ev.Payload.BidQty), "ask_qty": optInt(ev.Payload.AskQty), "last_paise": optInt(ev.Payload.LastPaise)}, &res); err != nil {
		// The matcher may or may not have matched this quote. Do not guess and do not stop the market feed: any execution it
		// did produce is applied from its own state, now if it is reachable or by the background sync once it is back.
		s.Log.Warn("paper quote outcome unknown", "event_id", ev.EventID, "err", err)
		n, serr := s.syncPaper(ctx)
		if serr != nil {
			s.Log.Warn("matcher state unreadable; fills will be applied when it is reachable again", "err", serr)
			return 0, nil
		}
		return n, nil
	}
	if len(res.Fills) == 0 {
		return 0, nil
	}
	return s.syncPaper(ctx)
}

// SyncPaper reads the matcher's authoritative state and applies it: ledger
// projection, balances, positions and any fill not yet applied.
func (s *Service) SyncPaper(ctx context.Context) error {
	_, err := s.syncPaper(ctx)
	return err
}

func (s *Service) syncPaper(ctx context.Context) (int, error) {
	st, ev, err := s.readPaperState(ctx)
	if err != nil {
		return 0, err
	}
	applied := 0
	err = s.inTx(ctx, func(tx pgx.Tx) error {
		// Several paths read the matcher's state (quotes, cancels, the background sync). Applying it is serialised so two
		// readers cannot both decide the same ledger transaction or fill is new.
		if _, err := tx.Exec(ctx, "SELECT pg_advisory_xact_lock(hashtext('iatp:paper-sync'))"); err != nil {
			return err
		}
		now, err := s.platformNow(ctx, tx)
		if err != nil {
			return err
		}
		if err := s.projectLedger(ctx, tx, st, now); err != nil {
			return err
		}
		fills := append([]paperFill(nil), st.Fills...)
		sort.SliceStable(fills, func(i, k int) bool {
			if fills[i].ExecutedAt != fills[k].ExecutedAt {
				return fills[i].ExecutedAt < fills[k].ExecutedAt
			}
			return fills[i].ExecutionID < fills[k].ExecutionID
		})
		for _, f := range fills {
			ok, err := s.applyFill(ctx, tx, f, ev, now)
			if err != nil {
				return err
			}
			if ok {
				applied++
			}
		}
		return nil
	})
	return applied, err
}

// projectLedger mirrors the paper platform's ledger. The paper platform owns
// the ledger; this is a projection used for reads and for the reservation
// arithmetic. An unbalanced transaction is refused, which blocks further fills.
func (s *Service) projectLedger(ctx context.Context, tx pgx.Tx, st *paperState, now time.Time) error {
	type entry struct {
		EntryID       string      `json:"entry_id"`
		TransactionID string      `json:"transaction_id"`
		Mode          string      `json:"mode"`
		LedgerAccount string      `json:"ledger_account"`
		Debit         json.Number `json:"debit_paise"`
		Credit        json.Number `json:"credit_paise"`
		PostedAt      time.Time   `json:"posted_at"`
	}
	byTx := map[string][]entry{}
	raws := map[string]json.RawMessage{}
	var order []string
	for _, raw := range st.LedgerEntries {
		if err := contracts.ValidateAs(contracts.LedgerEntry, raw); err != nil {
			return fmt.Errorf("paper ledger entry rejected: %w", err)
		}
		var e entry
		if err := json.Unmarshal(raw, &e); err != nil {
			return err
		}
		if err := s.Mode.Check(e.Mode); err != nil {
			return err
		}
		if _, seen := byTx[e.TransactionID]; !seen {
			order = append(order, e.TransactionID)
		}
		byTx[e.TransactionID] = append(byTx[e.TransactionID], e)
		raws[e.EntryID] = raw
	}
	for _, txid := range order {
		var exists bool
		if err := tx.QueryRow(ctx, "SELECT EXISTS (SELECT 1 FROM ledger.ledger_transactions WHERE transaction_id=$1)", txid).Scan(&exists); err != nil {
			return err
		}
		if exists {
			continue
		}
		var debit, credit int64
		posted := now
		for _, e := range byTx[txid] {
			debit += num(e.Debit)
			credit += num(e.Credit)
			posted = e.PostedAt
		}
		if debit != credit {
			return fmt.Errorf("ledger imbalance in paper transaction %s: debits %d != credits %d; refusing to project it", txid, debit, credit)
		}
		if _, err := tx.Exec(ctx, "INSERT INTO ledger.ledger_transactions (transaction_id, mode, debit_paise, credit_paise, posted_at) VALUES ($1,$2,$3,$4,$5)",
			txid, string(s.Mode), debit, credit, posted); err != nil {
			return err
		}
		for _, e := range byTx[txid] {
			if _, err := tx.Exec(ctx, `INSERT INTO ledger.ledger_entries (entry_id, transaction_id, doc, ledger_account, debit_paise, credit_paise, posted_at)
				VALUES ($1,$2,$3,$4,$5,$6,$7)`, e.EntryID, txid, raws[e.EntryID], e.LedgerAccount, num(e.Debit), num(e.Credit), e.PostedAt); err != nil {
				return err
			}
		}
	}
	for _, a := range st.Accounts {
		// The matcher reports free cash and its own open reserve separately. The projection keeps their sum,
		// so the flagship's reservations (which cover the same open orders) are subtracted exactly once.
		if _, err := tx.Exec(ctx, "UPDATE ledger.paper_accounts SET cash_paise=$1, native_reserved=$2, as_of=$3 WHERE account_ref=$4",
			num(a.CashPaise)+num(a.ReservedPaise), num(a.ReservedPaise), now, a.AccountRef); err != nil {
			return err
		}
	}
	for _, p := range st.Positions {
		var reserved int64
		if p.Reserved != nil {
			reserved = num(*p.Reserved)
		}
		if _, err := tx.Exec(ctx, `INSERT INTO ledger.paper_positions (account_ref, listing_id, quantity, reserved, as_of) VALUES ($1,$2,$3,$4,$5)
			ON CONFLICT (account_ref, listing_id) DO UPDATE SET quantity=EXCLUDED.quantity, reserved=EXCLUDED.reserved, as_of=EXCLUDED.as_of
			WHERE EXISTS (SELECT 1 FROM ledger.paper_accounts a WHERE a.account_ref = EXCLUDED.account_ref)`,
			p.AccountRef, p.ListingID, num(p.Quantity), reserved, now); err != nil {
			return err
		}
	}
	return nil
}

// applyFill applies one simulated execution exactly once (by execution_id).
func (s *Service) applyFill(ctx context.Context, tx pgx.Tx, f paperFill, ev adapter.Evidence, now time.Time) (bool, error) {
	var exists bool
	if err := tx.QueryRow(ctx, "SELECT EXISTS (SELECT 1 FROM workflow.fill_refs WHERE execution_id=$1)", f.ExecutionID).Scan(&exists); err != nil || exists {
		return false, err
	}
	o, err := s.lockOrder(ctx, tx, f.ClientOrderID)
	if errors.Is(err, errNotFound) {
		// A fill for an order the flagship never authorised is evidence of a bypass: record it, never apply it.
		return false, s.openCase(ctx, tx, "ws_unassigned", "UNAUTHORISED_FILL", "critical", now,
			map[string]any{"execution_id": f.ExecutionID, "client_order_id": f.ClientOrderID}, []map[string]any{evidenceRef(ev)})
	}
	if err != nil {
		return false, err
	}
	qty, price := num(f.Quantity), num(f.PricePaise)
	executed, err := time.Parse(time.RFC3339Nano, f.ExecutedAt)
	if err != nil {
		return false, err
	}
	bad := ""
	switch {
	case qty <= 0 || price <= 0:
		bad = "non-positive quantity or price"
	case f.ListingID != o.ListingID || f.AccountRef != o.AccountRef || f.Side != o.Side:
		bad = "fill does not match the order's listing, account or side"
	case o.Cumulative+qty > o.Quantity:
		bad = fmt.Sprintf("cumulative fill %d would exceed the order quantity %d", o.Cumulative+qty, o.Quantity)
	case o.Side == "BUY" && price > o.LimitPaise, o.Side == "SELL" && price < o.LimitPaise:
		bad = "fill price violates the order's limit"
	case IsTerminal(o.State) && o.State != "CANCELLED":
		bad = "fill reported for an order already " + o.State
	}
	if bad != "" {
		if err := s.openCase(ctx, tx, o.WorkspaceID, "INVALID_FILL", "critical", now, map[string]any{"order_id": o.OrderID, "execution_id": f.ExecutionID, "problem": bad},
			[]map[string]any{evidenceRef(ev)}); err != nil {
			return false, err
		}
		if !IsTerminal(o.State) && o.State != "UNKNOWN" {
			return false, s.transition(ctx, tx, o, "UNKNOWN", "inconsistent execution evidence: "+bad, nil, evidenceRef(ev), now)
		}
		return false, nil
	}
	if o.State == "CANCELLED" {
		// The matcher closed the remainder and then reported a fill: keep the evidence, raise a case, do not rewrite history.
		return false, s.openCase(ctx, tx, o.WorkspaceID, "FILL_AFTER_CANCEL", "critical", now,
			map[string]any{"order_id": o.OrderID, "execution_id": f.ExecutionID}, []map[string]any{evidenceRef(ev)})
	}
	fill := map[string]any{"schema_version": contracts.Fill, "execution_id": f.ExecutionID, "order_id": o.OrderID, "listing_id": o.ListingID,
		"account_ref": o.AccountRef, "mode": string(s.Mode), "side": o.Side, "quantity": qty, "price_paise": price, "executed_at": utc(executed),
		"fee_breakdown_ref": nil, "simulated": true, "source": map[string]any{"component": cPaper, "broker": nil, "native_schema": nil}}
	if err := contracts.ValidateValue(contracts.Fill, fill); err != nil {
		return false, err
	}
	if _, err := tx.Exec(ctx, "INSERT INTO workflow.fill_refs (execution_id, order_id, doc, quantity, price_paise, executed_at) VALUES ($1,$2,$3,$4,$5,$6)",
		f.ExecutionID, o.OrderID, fill, qty, price, executed); err != nil {
		return false, err
	}
	o.Cumulative += qty
	remaining := o.Quantity - o.Cumulative
	to := "PARTIALLY_FILLED"
	if remaining == 0 {
		to = "FILLED"
	} else if o.State == "CANCEL_PENDING" {
		to = "CANCEL_PENDING" // a fill that races the cancel is kept; the remainder is still being closed
	}
	native := "paper:fill"
	if err := s.transition(ctx, tx, o, to, "", &native, evidenceRef(ev), now); err != nil {
		return false, err
	}
	if remaining == 0 {
		if err := s.releaseReservation(ctx, tx, o, "filled", now); err != nil {
			return false, err
		}
	} else if err := s.shrinkReservation(ctx, tx, o); err != nil {
		return false, err
	}
	if _, err := tx.Exec(ctx, "INSERT INTO workflow.outbox (order_id, kind, payload, state) VALUES ($1,'evidence',$2,'pending')", o.OrderID,
		map[string]any{"execution_id": f.ExecutionID}); err != nil {
		return false, err
	}
	if err := s.emit(ctx, tx, o.WorkspaceID, "fill.applied", o.CorrelationID, now, cPaper, map[string]any{"order_id": o.OrderID,
		"execution_id": f.ExecutionID, "quantity": qty, "price_paise": price, "cumulative_quantity": o.Cumulative, "simulated": true}); err != nil {
		return false, err
	}
	return true, s.audit(ctx, tx, o.WorkspaceID, o.CorrelationID, "paper-matcher", "fill.apply", "ok", now, map[string]any{"order_id": o.OrderID,
		"execution_id": f.ExecutionID, "quantity": qty, "price_paise": price})
}

// shrinkReservation keeps only what the unfilled remainder can still spend.
func (s *Service) shrinkReservation(ctx context.Context, tx pgx.Tx, o *Order) error {
	remaining := o.Quantity - o.Cumulative
	if o.Side == "SELL" {
		_, err := tx.Exec(ctx, "UPDATE workflow.reservations SET reserved_units=$1, exposure_paise=$2 WHERE order_id=$3 AND status='open'",
			remaining, remaining*o.LimitPaise, o.OrderID)
		return err
	}
	// BUY: remaining notional at the limit plus the proportional share of the fee ceiling, rounded up.
	var feeCeiling int64
	if err := tx.QueryRow(ctx, "SELECT (doc->'terms'->>'fee_ceiling_paise')::bigint FROM workflow.proposals WHERE proposal_id=$1", o.ProposalID).Scan(&feeCeiling); err != nil {
		return err
	}
	reserve := remaining*o.LimitPaise + (feeCeiling*remaining+o.Quantity-1)/o.Quantity
	_, err := tx.Exec(ctx, "UPDATE workflow.reservations SET reserved_paise=$1, exposure_paise=$2 WHERE order_id=$3 AND status='open'",
		reserve, remaining*o.LimitPaise, o.OrderID)
	return err
}

// ---------------------------------------------------------------- evidence, cancel, reconciliation

func (s *Service) runEvidence(ctx context.Context, j *job) error {
	var payload struct {
		ExecutionID string `json:"execution_id"`
	}
	_ = json.Unmarshal(j.Payload, &payload)
	o, err := scanOrder(s.DB.QueryRow(ctx, "SELECT "+orderCols+" FROM workflow.orders WHERE order_id=$1", j.OrderID))
	if err != nil {
		return err
	}
	var qty, price, cumulative, ordinal int64
	var executed time.Time
	if err := s.DB.QueryRow(ctx, `SELECT f.quantity, f.price_paise, f.executed_at,
			(SELECT COALESCE(SUM(quantity),0) FROM workflow.fill_refs g WHERE g.order_id=f.order_id AND (g.executed_at, g.execution_id) <= (f.executed_at, f.execution_id)),
			(SELECT COUNT(*) FROM workflow.fill_refs g WHERE g.order_id=f.order_id AND (g.executed_at, g.execution_id) <= (f.executed_at, f.execution_id))
		FROM workflow.fill_refs f WHERE f.execution_id=$1`, payload.ExecutionID).Scan(&qty, &price, &executed, &cumulative, &ordinal); err != nil {
		return err
	}
	state := "PARTIALLY_FILLED"
	if cumulative == o.Quantity {
		state = "FILLED"
	}
	var lastErr string
	// Lifecycle authority: the OMS journals the execution. Idempotent on event_id and fill_id.
	var omsRes struct {
		ReconciliationReason *string `json:"reconciliation_reason"`
	}
	if _, err := s.Ad.Call(ctx, cOMS, "evidence", map[string]any{"order_id": o.OrderID, "event_id": payload.ExecutionID, "sequence": ordinal,
		"observed_at": utc(executed), "state": state, "cumulative_quantity": cumulative,
		"fill": map[string]any{"fill_id": payload.ExecutionID, "quantity": qty, "price_paise": price}}, &omsRes); err != nil {
		lastErr = "oms: " + err.Error()
	} else if omsRes.ReconciliationReason != nil {
		lastErr = "oms reconciliation: " + *omsRes.ReconciliationReason
	}
	// Receipt evidence: the gateway records cumulative quantity only (it has no price or execution id).
	if gid := nativeString(o, "gateway", "order_id"); gid != "" {
		var gw struct {
			Accepted bool `json:"accepted"`
		}
		if _, err := s.Ad.Call(ctx, cGateway, "report", map[string]any{"order_id": gid, "broker_order_id": nativeString(o, "gateway", "broker_order_id"),
			"state": state, "filled_quantity": cumulative, "as_of": utc(executed)}, &gw); err != nil {
			lastErr += " gateway: " + err.Error()
		}
	}
	return s.inTx(ctx, func(tx pgx.Tx) error {
		if lastErr == "" {
			return s.finish(ctx, tx, j, "done", "")
		}
		now, err := s.platformNow(ctx, tx)
		if err != nil {
			return err
		}
		// The economic effect is already recorded from the matcher. A lifecycle mirror that disagrees or is unreachable is a reconciliation case, not a retry storm.
		if err := s.openCase(ctx, tx, o.WorkspaceID, "LIFECYCLE_MIRROR_MISMATCH", "warning", now,
			map[string]any{"order_id": o.OrderID, "execution_id": payload.ExecutionID, "problem": lastErr}, nil); err != nil {
			return err
		}
		return s.finish(ctx, tx, j, "failed", lastErr)
	})
}

func (s *Service) runCancel(ctx context.Context, j *job) error {
	o, err := scanOrder(s.DB.QueryRow(ctx, "SELECT "+orderCols+" FROM workflow.orders WHERE order_id=$1", j.OrderID))
	if err != nil {
		return err
	}
	if o.State != "CANCEL_PENDING" {
		return s.inTx(ctx, func(tx pgx.Tx) error { return s.finish(ctx, tx, j, "done", "order already "+o.State) })
	}
	now, err := s.Now(ctx)
	if err != nil {
		return err
	}
	var res struct {
		Status    string       `json:"status"`
		Remaining *json.Number `json:"remaining_quantity"`
	}
	cancelEv, cerr := s.Ad.Call(ctx, cPaper, "cancel", map[string]any{"paper_order_id": nativeString(o, "paper", "paper_order_id"), "as_of": utc(now)}, &res)
	// Whatever the cancel returned, the matcher's state is the authority: apply every fill it holds before closing anything.
	if _, serr := s.syncPaper(ctx); serr != nil {
		cerr = errors.Join(cerr, serr)
	}
	err = s.inTx(ctx, func(tx pgx.Tx) error {
		lo, err := s.lockOrder(ctx, tx, o.OrderID)
		if err != nil {
			return err
		}
		switch {
		case lo.State == "FILLED":
			return s.finish(ctx, tx, j, "done", "fill won the race with the cancel")
		case cerr != nil && !definitive(cerr):
			if err := s.transition(ctx, tx, lo, "UNKNOWN", "cancel outcome unknown: "+cerr.Error(), nil, nil, now); err != nil {
				return err
			}
			return s.finish(ctx, tx, j, "uncertain", cerr.Error())
		case cerr != nil:
			// The matcher definitively refused the cancel (for example, nothing left to cancel) and the order is not filled: unknown.
			if err := s.transition(ctx, tx, lo, "UNKNOWN", "matcher refused the cancel: "+cerr.Error(), nil, nil, now); err != nil {
				return err
			}
			return s.finish(ctx, tx, j, "uncertain", cerr.Error())
		}
		native := "paper:" + res.Status
		if err := s.transition(ctx, tx, lo, "CANCELLED", fmt.Sprintf("remaining %d units closed; %d units filled are kept", lo.Quantity-lo.Cumulative, lo.Cumulative),
			&native, evidenceRef(cancelEv), now); err != nil {
			return err
		}
		if err := s.releaseReservation(ctx, tx, lo, "cancelled", now); err != nil {
			return err
		}
		return s.finish(ctx, tx, j, "done", "")
	})
	if err != nil {
		return err
	}
	// Mirror the terminal state into the lifecycle journal and the receipt log, after fills were flushed.
	if _, derr := s.DrainOutboxKind(ctx, "evidence"); derr != nil {
		s.Log.Warn("evidence flush before OMS cancel failed", "err", derr)
	}
	final, err := scanOrder(s.DB.QueryRow(ctx, "SELECT "+orderCols+" FROM workflow.orders WHERE order_id=$1", o.OrderID))
	if err != nil || final.State != "CANCELLED" {
		return err
	}
	var cur struct {
		Event struct {
			Version json.Number `json:"version"`
		} `json:"event"`
	}
	if _, err := s.Ad.Call(ctx, cOMS, "get_order", map[string]any{"order_id": o.OrderID}, &cur); err == nil {
		if _, err := s.Ad.Call(ctx, cOMS, "cancel", map[string]any{"order_id": o.OrderID, "request_id": o.CommandID + "-cancel", "expected_version": num(cur.Event.Version)}, nil); err != nil {
			s.Log.Warn("OMS cancel mirror failed", "order_id", o.OrderID, "err", err)
		}
	}
	if gid := nativeString(o, "gateway", "order_id"); gid != "" {
		if _, err := s.Ad.Call(ctx, cGateway, "cancel", map[string]any{"client_id": o.CommandID + "-cancel", "order_id": gid}, nil); err != nil {
			s.Log.Warn("gateway cancel mirror failed", "order_id", o.OrderID, "err", err)
		}
	}
	return nil
}

// DrainOutboxKind processes ready jobs of one kind.
func (s *Service) DrainOutboxKind(ctx context.Context, kind string) (int, error) {
	n := 0
	for {
		var id int64
		err := s.DB.QueryRow(ctx, "SELECT job_id FROM workflow.outbox WHERE kind=$1 AND state='pending' ORDER BY job_id LIMIT 1", kind).Scan(&id)
		if errors.Is(err, pgx.ErrNoRows) {
			return n, nil
		}
		if err != nil {
			return n, err
		}
		if _, err := s.RunOutboxOnce(ctx); err != nil {
			return n, err
		}
		n++
		if n > 1000 {
			return n, errors.New("outbox drain did not converge")
		}
	}
}

// ReconcileUnknown resolves orders whose outcome is unknown, using only the
// matcher's authoritative state. An order the matcher holds becomes SUBMITTED
// (and its fills are applied). An order the matcher is reachable for and does
// not hold was definitively not accepted: it is re-queued for a single
// idempotent dispatch while its command is still valid, and rejected otherwise.
// If the matcher cannot be read, nothing changes and the reservation is kept.
func (s *Service) ReconcileUnknown(ctx context.Context) (int, error) {
	rows, err := s.DB.Query(ctx, "SELECT order_id FROM workflow.orders WHERE state='UNKNOWN' ORDER BY created_at")
	if err != nil {
		return 0, err
	}
	var ids []string
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return 0, err
		}
		ids = append(ids, id)
	}
	rows.Close()
	if len(ids) == 0 {
		return 0, nil
	}
	st, ev, err := s.readPaperState(ctx)
	if err != nil {
		return 0, nil // matcher unreachable: stay UNKNOWN, keep reservations, try again later
	}
	held := map[string]string{}
	status := map[string]string{}
	for _, po := range st.Orders {
		held[po.ClientOrderID] = po.PaperOrderID
		status[po.ClientOrderID] = po.Status
	}
	resolved := 0
	for _, id := range ids {
		err := s.inTx(ctx, func(tx pgx.Tx) error {
			plat, err := s.platform(ctx, tx)
			if err != nil {
				return err
			}
			now := plat.VirtualNow
			o, err := s.lockOrder(ctx, tx, id)
			if err != nil || o.State != "UNKNOWN" {
				return err
			}
			if pid, ok := held[id]; ok {
				setNative(o, "paper", map[string]any{"paper_order_id": pid, "status": status[id], "evidence": evidenceRef(ev)})
				native := "paper:" + status[id]
				to, reason := "SUBMITTED", "matcher holds the order (authoritative evidence)"
				if isClosed(status[id]) && o.Cumulative < o.Quantity {
					to, reason = "CANCELLED", "matcher reports the remainder closed"
				}
				if err := s.transition(ctx, tx, o, to, reason, &native, evidenceRef(ev), now); err != nil {
					return err
				}
				if to == "CANCELLED" {
					if err := s.releaseReservation(ctx, tx, o, "cancelled", now); err != nil {
						return err
					}
				}
				_, err = tx.Exec(ctx, "UPDATE workflow.outbox SET state='done', updated_at=now() WHERE order_id=$1 AND state='uncertain'", id)
				resolved++
				return err
			}
			// Definitive non-acceptance by the matcher.
			var deadline time.Time
			var attempts int
			var cmd []byte
			if err := tx.QueryRow(ctx, "SELECT command FROM workflow.orders WHERE order_id=$1", id).Scan(&cmd); err != nil {
				return err
			}
			var c struct {
				Deadline time.Time `json:"deadline"`
			}
			_ = json.Unmarshal(cmd, &c)
			deadline = c.Deadline
			_ = tx.QueryRow(ctx, "SELECT attempts FROM workflow.outbox WHERE order_id=$1 AND kind='dispatch'", id).Scan(&attempts)
			resolved++
			if now.Before(deadline) && attempts < 3 && !plat.KillSwitch && o.Cumulative == 0 {
				_, err := tx.Exec(ctx, "UPDATE workflow.outbox SET state='pending', last_error='matcher confirmed non-acceptance; single idempotent re-dispatch', updated_at=now() WHERE order_id=$1 AND kind='dispatch' AND state='uncertain'", id)
				return err
			}
			if err := s.transition(ctx, tx, o, "REJECTED", "matcher confirmed it never accepted the order", nil, evidenceRef(ev), now); err != nil {
				return err
			}
			if err := s.releaseReservation(ctx, tx, o, "definitive non-acceptance", now); err != nil {
				return err
			}
			_, err = tx.Exec(ctx, "UPDATE workflow.outbox SET state='done', updated_at=now() WHERE order_id=$1 AND state='uncertain'", id)
			return err
		})
		if err != nil {
			return resolved, err
		}
	}
	if _, err := s.syncPaper(ctx); err != nil {
		return resolved, err
	}
	return resolved, nil
}

func isClosed(nativeStatus string) bool {
	switch nativeStatus {
	case "CANCELLED", "CANCELED", "REJECTED", "EXPIRED":
		return true
	}
	return false
}

// openCase records a reconciliation case. Cases are never corrected destructively.
func (s *Service) openCase(ctx context.Context, tx pgx.Tx, workspace, category, severity string, now time.Time, evidence map[string]any, sources []map[string]any) error {
	if len(sources) == 0 {
		sources = []map[string]any{{"kind": "coordinator", "id": category, "hash": nil}}
	}
	// One case per (category, execution): the matcher's state is re-read often and must not open the same case twice.
	if exec, ok := evidence["execution_id"].(string); ok {
		var exists bool
		if err := tx.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM operations.reconciliation_cases WHERE doc->>'category'=$1 AND doc->'evidence'->>'execution_id'=$2)`,
			category, exec).Scan(&exists); err != nil || exists {
			return err
		}
	}
	id := newID("case")
	doc := map[string]any{"schema_version": contracts.ReconciliationCase, "case_id": id, "mode": string(s.Mode), "workspace_id": workspace,
		"cutoff": utc(now), "category": category, "severity": severity, "status": "open", "sources": sources, "evidence": evidence,
		"review_history": []any{}, "opened_at": utc(now)}
	if workspace == "ws_unassigned" {
		// Stored under the first workspace an operator can see; the case itself says it is unassigned.
		if err := tx.QueryRow(ctx, "SELECT workspace_id FROM identity.workspaces ORDER BY workspace_id LIMIT 1").Scan(&workspace); err != nil {
			return err
		}
		doc["workspace_id"] = workspace
		evidence["unassigned"] = true
	}
	if err := contracts.ValidateValue(contracts.ReconciliationCase, doc); err != nil {
		return err
	}
	if _, err := tx.Exec(ctx, "INSERT INTO operations.reconciliation_cases (case_id, workspace_id, doc, status, opened_at) VALUES ($1,$2,$3,'open',$4)", id, workspace, doc, now); err != nil {
		return err
	}
	return s.emit(ctx, tx, workspace, "reconciliation.case", id, now, "coordinator", map[string]any{"case_id": id, "category": category, "severity": severity})
}
