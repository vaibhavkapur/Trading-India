package coordinator

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/adapter"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/money"
)

// PreviewRequest is a typed order intent. It may come from the order form or
// from the planner; either way every field is validated here and nothing in it
// can grant permission.
type PreviewRequest struct {
	AccountRef string  `json:"account_ref"`
	ListingID  string  `json:"listing_id,omitempty"`
	Symbol     string  `json:"symbol,omitempty"`
	Exchange   string  `json:"exchange,omitempty"`
	Side       string  `json:"side"`
	Quantity   int64   `json:"quantity"`
	OrderType  string  `json:"order_type"`
	Product    string  `json:"product"`
	TIF        string  `json:"tif"`
	LimitPaise int64   `json:"limit_paise"`
	IntentID   *string `json:"intent_id,omitempty"`
	// ReplacesOrderID links a replacement proposal to the terminal order it replaces. Set only by Replace, never
	// decoded from a request.
	ReplacesOrderID string `json:"-"`
}

// Decision is one deterministic check recorded on a proposal.
type Decision struct {
	Kind     string         `json:"kind"`
	Outcome  string         `json:"outcome"` // pass | deny | unavailable
	Reasons  []string       `json:"reasons"`
	Evidence map[string]any `json:"evidence"`
	blocking bool
}

func localEvidence(id string, v any) map[string]any {
	var hash any
	if h, err := canon.HashValue(v); err == nil {
		hash = h
	}
	return map[string]any{"kind": "coordinator_check", "id": id, "hash": hash}
}

// Proposal is the stored proposal row.
type Proposal struct {
	ProposalID    string          `json:"proposal_id"`
	WorkspaceID   string          `json:"workspace_id"`
	OwnerID       string          `json:"owner_id"`
	AccountRef    string          `json:"account_ref"`
	Status        string          `json:"status"`
	TermsHash     *string         `json:"terms_hash"`
	Doc           json.RawMessage `json:"proposal"`
	NativeGate    json.RawMessage `json:"native_gate,omitempty"`
	CorrelationID string          `json:"correlation_id"`
	CreatedAt     time.Time       `json:"created_at"`
	ExpiresAt     *time.Time      `json:"expires_at"`
	// ReplacesOrderID is set when this proposal replaces a terminal order (cancel-and-replace amendment).
	ReplacesOrderID *string `json:"replaces_order_id,omitempty"`
}

type instrumentRef struct {
	ListingID string `json:"listing_id"`
	ISIN      string `json:"isin"`
	Exchange  string `json:"exchange"`
	Symbol    string `json:"symbol"`
	TickPaise int64  `json:"tick_paise"`
	LotSize   int64  `json:"lot_size"`
}

// Preview runs the deterministic preview pipeline and stores the resulting
// proposal. A proposal that fails any check is stored REJECTED with its
// reasons and returned with a 422; nothing is dispatched in either case.
func (s *Service) Preview(ctx context.Context, p Principal, req PreviewRequest) (*Proposal, error) {
	plat, err := s.platform(ctx, s.DB)
	if err != nil {
		return nil, err
	}
	now := plat.VirtualNow
	risk := s.Sc.Policy.Risk
	correlation := newID("corr")

	// ---- shape (400): nothing is stored for a malformed request
	req.Side, req.OrderType, req.Product, req.TIF = strings.ToUpper(req.Side), strings.ToUpper(req.OrderType), strings.ToUpper(req.Product), strings.ToUpper(req.TIF)
	if req.AccountRef == "" || (req.ListingID == "") == (req.Symbol == "") {
		return nil, apiErr(400, "INVALID_INPUT", "account_ref and exactly one of listing_id or symbol are required")
	}
	if req.Side != "BUY" && req.Side != "SELL" {
		return nil, apiErr(400, "INVALID_INPUT", "side must be BUY or SELL")
	}
	if req.Quantity <= 0 || req.LimitPaise < 0 {
		return nil, apiErr(400, "INVALID_INPUT", "quantity must be a positive integer of units")
	}
	acct, err := s.account(ctx, s.DB, req.AccountRef, p.WorkspaceID)
	if err != nil {
		return nil, err
	}

	// ---- instrument resolution (409 when ambiguous: the user must choose)
	resolveReq := map[string]any{"as_of": s.Sc.Manifest.MarketDate}
	if req.ListingID != "" {
		resolveReq["listing_id"] = req.ListingID
	} else {
		resolveReq["symbol"] = strings.ToUpper(req.Symbol)
		if req.Exchange != "" {
			resolveReq["exchange"] = strings.ToUpper(req.Exchange)
		}
	}
	var resolved struct {
		Instrument instrumentRef `json:"instrument"`
	}
	instEv, err := s.Ad.Call(ctx, cInstrument, "resolve", resolveReq, &resolved)
	switch adapter.Code(err) {
	case "":
		if err != nil {
			return nil, err
		}
	case "AMBIGUOUS":
		var ae *adapter.Error
		errors.As(err, &ae)
		var native struct {
			Candidates []json.RawMessage `json:"candidates"`
		}
		_ = json.Unmarshal(ae.Native, &native)
		return nil, &APIError{Status: 409, Code: "AMBIGUOUS_INSTRUMENT", Message: "the symbol is listed on more than one venue; choose a listing", Detail: map[string]any{"candidates": native.Candidates}}
	case "NOT_FOUND", "INVALID_INPUT", "UNSUPPORTED":
		return nil, apiErr(422, "UNKNOWN_INSTRUMENT", "instrument could not be resolved: %v", err)
	default:
		return nil, apiErr(503, "INSTRUMENT_SERVICE_UNAVAILABLE", "%v", err)
	}
	inst := resolved.Instrument

	var decisions []Decision
	add := func(kind string, reasons []string, evidence map[string]any) {
		d := Decision{Kind: kind, Outcome: "pass", Reasons: reasons, Evidence: evidence, blocking: true}
		if len(reasons) > 0 {
			d.Outcome = "deny"
		} else {
			d.Reasons = []string{}
		}
		decisions = append(decisions, d)
	}
	unavailable := func(kind string, err error, component, op string) {
		decisions = append(decisions, Decision{Kind: kind, Outcome: "unavailable", blocking: true,
			Reasons:  []string{fmt.Sprintf("%s is unavailable (%s); a mandatory check cannot be skipped", component, adapter.Code(err))},
			Evidence: map[string]any{"kind": "adapter_call", "id": component + "." + op, "hash": nil}})
	}

	terms := Terms{Mode: string(s.Mode), WorkspaceID: p.WorkspaceID, AccountRef: acct.Ref, Broker: acct.Broker, ListingID: inst.ListingID,
		Side: req.Side, Quantity: req.Quantity, OrderType: req.OrderType, LimitPaise: req.LimitPaise, Product: req.Product, TIF: req.TIF,
		PolicyRevision: plat.PolicyRevision, FeeScheduleRevision: plat.FeeRevision,
		ExpiresAt: utc(now.Add(time.Duration(risk.ProposalTTLSeconds) * time.Second))}
	terms.Route.Broker, terms.Route.Exchange = acct.Broker, inst.Exchange

	// ---- supported order shape, tick, lot, quantity, overflow
	var shape []string
	if !contains(risk.AllowedOrderTypes, req.OrderType) {
		shape = append(shape, "order type "+orDash(req.OrderType)+" is not supported; only LIMIT orders are accepted")
	}
	if !contains(risk.AllowedProducts, req.Product) {
		shape = append(shape, "product "+orDash(req.Product)+" is not supported; only DELIVERY is accepted")
	}
	if !contains(risk.AllowedTIF, req.TIF) {
		shape = append(shape, "time in force "+orDash(req.TIF)+" is not supported; only DAY is accepted")
	}
	if req.Quantity > risk.MaxOrderQuantity {
		shape = append(shape, fmt.Sprintf("quantity %d exceeds the maximum order quantity %d", req.Quantity, risk.MaxOrderQuantity))
	}
	if req.LimitPaise <= 0 {
		shape = append(shape, "a positive limit price is required")
	} else if !money.OnTick(money.Paise(req.LimitPaise), money.Paise(inst.TickPaise)) {
		shape = append(shape, fmt.Sprintf("limit %s is not a multiple of the tick size %s", money.Paise(req.LimitPaise), money.Paise(inst.TickPaise)))
	}
	if inst.LotSize <= 0 || req.Quantity%inst.LotSize != 0 {
		shape = append(shape, fmt.Sprintf("quantity %d is not a multiple of the lot size %d", req.Quantity, inst.LotSize))
	}
	notional, nerr := terms.Notional()
	if nerr != nil {
		shape = append(shape, "notional overflows exact arithmetic")
	}
	if sec, ok := s.Sc.Security(inst.ISIN); !ok || !sec.ExecutionCatalog {
		shape = append(shape, inst.Symbol+" is not in the paper execution catalog (research and portfolio only)")
	}
	add("instrument", shape, evidenceRef(instEv))

	// ---- grant: the account owner must hold a live grant with orders.paper
	g, why, err := s.activeGrant(ctx, s.DB, acct.Ref, p.WorkspaceID, "orders.paper", now)
	if err != nil {
		return nil, err
	}
	var grantReasons []string
	if why != "" {
		grantReasons = append(grantReasons, why)
	} else if g.OwnerID != p.UserID {
		grantReasons = append(grantReasons, "only the account owner can create an order proposal for this account")
	}
	if plat.KillSwitch {
		grantReasons = append(grantReasons, "the kill switch is active; no new risk can be proposed")
	}
	add("grant", grantReasons, localEvidence("grant:"+g.ID, map[string]any{"grant_id": g.ID, "grant_version": g.Version, "as_of": utc(now)}))

	shapeOK := len(shape) == 0
	var feeTotal int64
	feeComponents := []any{}
	var snapshotDoc map[string]any
	var quotes []Quote

	// ---- quote: fresh, connected, with the side the order trades against
	snapshotDoc, quotes, err = s.Snapshot(ctx, s.DB, inst.ListingID, now)
	if err != nil {
		return nil, err
	}
	rq, found := quoteFor(quotes, acct.Broker)
	var quoteReasons []string
	if shapeOK {
		quoteReasons = s.checkQuote(rq, found, terms, now)
	} else {
		quoteReasons = s.checkQuote(rq, found, Terms{Broker: terms.Broker, ListingID: terms.ListingID, Side: terms.Side, LimitPaise: refOr(rq, terms.Side, terms.LimitPaise)}, now)
	}
	snapRef := map[string]any{"kind": "market_snapshot", "id": snapshotDoc["snapshot_id"], "hash": snapshotDoc["source_checksum"]}
	add("quote", quoteReasons, snapRef)

	if shapeOK {
		// The component checks are independent of one another, so the ones that do not need the fee estimate run
		// concurrently with it. Decisions are appended afterwards in a fixed order, so the proposal document does
		// not depend on which call returned first.
		var wg sync.WaitGroup
		var crossDs []Decision
		var compD, termD Decision
		var crossErr, compErr error
		wg.Add(2)
		// ---- consolidated cross-broker risk (cross-broker-portfolio-risk)
		go func(t Terms) {
			defer wg.Done()
			crossDs, crossErr = s.crossBrokerDecision(ctx, p, t, now)
		}(terms)
		// ---- independent second opinion (trading-terminal preview). Advisory: it has its own fee model and a
		// clock frozen at start, so disagreement is disclosed on the proposal rather than treated as authority.
		var tp struct {
			Eligible     bool         `json:"eligible"`
			ChargesPaise *json.Number `json:"charges_paise"`
			Checks       []struct {
				Name, State, Detail string
			} `json:"checks"`
		}
		var tev adapter.Evidence
		var terr error
		go func() {
			defer wg.Done()
			tev, terr = s.Ad.Call(ctx, cTerminal, "preview", map[string]any{"as_of": utc(now), "ticket": map[string]any{"account_ref": acct.Ref,
				"listing_id": inst.ListingID, "side": req.Side, "quantity": req.Quantity, "limit_paise": req.LimitPaise, "product": req.Product}}, &tp)
		}()
		// ---- compliance policy, rate gate and kill switch (sebi-algo-compliance-engine; dispatch disabled)
		if why == "" {
			wg.Add(1)
			go func(t Terms) {
				defer wg.Done()
				compD, compErr = s.complianceDecision(ctx, acct, inst, t, g, rq, now)
			}(terms)
		}

		// ---- fee estimate (trading-tax-cost-engine)
		var fee struct {
			TotalPaise json.Number `json:"total_paise"`
			Components []struct {
				Name   string `json:"name"`
				Amount string `json:"amount_micro_inr"`
			} `json:"components"`
			ScheduleID string `json:"schedule_id"`
		}
		feeEv, err := s.Ad.Call(ctx, cFees, "estimate", map[string]any{"broker": acct.Broker, "exchange": inst.Exchange, "side": req.Side,
			"quantity": req.Quantity, "price_paise": req.LimitPaise, "trade_date": s.Sc.Manifest.MarketDate}, &fee)
		if err != nil {
			unavailable("fee", err, cFees, "estimate")
		} else {
			feeTotal = num(fee.TotalPaise)
			for _, c := range fee.Components {
				if _, perr := money.ParseMicro(c.Amount); perr != nil {
					wg.Wait()
					return nil, fmt.Errorf("fee component %s is not an exact 10^-4 INR amount: %w", c.Name, perr)
				}
				feeComponents = append(feeComponents, map[string]any{"name": c.Name, "amount_micro_inr": c.Amount})
			}
			// Fee ceiling = estimate + buffer, rounded up to a whole paisa.
			terms.FeeCeilingPaise = (feeTotal*(10000+risk.FeeCeilingBufferBps) + 9999) / 10000
			add("fee", nil, evidenceRef(feeEv))
		}

		// ---- account-level risk, including open reservations (re-run atomically at submit)
		lr, err := s.checkLocalRisk(ctx, s.DB, terms, now, false)
		if err != nil {
			wg.Wait()
			return nil, err
		}
		add("risk", lr.Reasons, localEvidence("account_limits:"+risk.Revision, map[string]any{"cash_available_paise": lr.CashAvailable,
			"free_units": lr.FreeUnits, "reserve_paise": lr.ReservePaise, "notional_paise": notional, "revision": risk.Revision}))

		// ---- route eligibility and ranking (smart-order-router; decision only)
		if d, err := s.routeDecision(ctx, p, acct, inst, terms, now, lr.CashAvailable); err != nil {
			unavailable("route", err, cRouter, "route")
		} else {
			decisions = append(decisions, d)
		}

		wg.Wait()
		if crossErr != nil {
			unavailable("risk", crossErr, cRisk, "assess")
		} else {
			decisions = append(decisions, crossDs...)
		}
		if why == "" {
			if compErr != nil {
				unavailable("compliance", compErr, cCompliance, "evaluate")
			} else {
				decisions = append(decisions, compD)
			}
		}
		termD = Decision{Kind: "risk", Outcome: "pass", Reasons: []string{}, Evidence: evidenceRef(tev)}
		switch {
		case terr != nil:
			termD.Outcome, termD.Reasons = "unavailable", []string{"trading-terminal second-opinion preview unavailable: " + terr.Error()}
			termD.Evidence = map[string]any{"kind": "adapter_call", "id": cTerminal + ".preview", "hash": nil}
		case !tp.Eligible:
			termD.Outcome = "deny"
			for _, c := range tp.Checks {
				if c.State != "pass" {
					termD.Reasons = append(termD.Reasons, "trading-terminal second opinion disagrees: "+c.Name+" "+c.Detail)
				}
			}
		case tp.ChargesPaise != nil && num(*tp.ChargesPaise) != feeTotal:
			termD.Reasons = []string{fmt.Sprintf("trading-terminal estimates charges of %s with its own fee model (fee engine: %s)", money.Paise(num(*tp.ChargesPaise)), money.Paise(feeTotal))}
		}
		decisions = append(decisions, termD)
	}

	// ---- assemble
	var rejection []string
	for _, d := range decisions {
		if d.blocking && d.Outcome != "pass" {
			for _, r := range d.Reasons {
				rejection = append(rejection, d.Kind+": "+r)
			}
		}
	}
	limitations := []string{
		"Simulated paper order on synthetic fixture data. Not an exchange order and not investment advice.",
		"Charges are an estimate from a fixture fee schedule, not contract-note charges.",
		"Risk thresholds are fixture examples, not regulatory requirements.",
	}
	for _, d := range decisions {
		if !d.blocking && len(d.Reasons) > 0 {
			limitations = append(limitations, d.Kind+": "+strings.Join(d.Reasons, "; "))
		}
	}

	proposalID := newID("prop")
	status := "AWAITING_APPROVAL"
	var nativeGate any
	var termsHash *string
	if len(rejection) == 0 {
		h, err := canon.HashValue(terms)
		if err != nil {
			return nil, err
		}
		// ---- register the exact terms with the approval authority (agentic-trading-platform Go gate)
		var gate map[string]any
		gateEv, gerr := s.Ad.Call(ctx, cAgent, "gate_propose", map[string]any{"as_of": utc(now), "terms": terms, "canonical_terms_hash": h}, &gate)
		switch {
		case gerr != nil && (adapter.Code(gerr) == "DENIED" || adapter.Code(gerr) == "INVALID_INPUT" || adapter.Code(gerr) == "UNSUPPORTED" || adapter.Code(gerr) == "CONFLICT"):
			decisions = append(decisions, Decision{Kind: "compliance", Outcome: "deny", blocking: true, Reasons: []string{"approval gate denied the terms: " + gerr.Error()},
				Evidence: map[string]any{"kind": "adapter_call", "id": cAgent + ".gate_propose", "hash": nil}})
			rejection = append(rejection, "approval gate: "+gerr.Error())
		case gerr != nil:
			unavailable("compliance", gerr, cAgent, "gate_propose")
			rejection = append(rejection, "approval gate is unavailable; a proposal cannot be approved without its authority")
		case fmt.Sprint(gate["decision"]) != "ALLOW" && fmt.Sprint(gate["native_status"]) != "PROPOSED":
			// The gate registered the terms and its own policy denied them: a result, not an error.
			why := fmt.Sprintf("approval gate policy denied the terms (%v): %v", gate["native_status"], gate["violations"])
			decisions = append(decisions, Decision{Kind: "compliance", Outcome: "deny", blocking: true, Reasons: []string{why}, Evidence: evidenceRef(gateEv)})
			rejection = append(rejection, why)
		default:
			gate["evidence"] = evidenceRef(gateEv)
			nativeGate = gate
			termsHash = &h
		}
	}
	if len(rejection) > 0 {
		status = "REJECTED"
	}
	decisionDocs := make([]any, 0, len(decisions))
	for _, d := range decisions {
		decisionDocs = append(decisionDocs, map[string]any{"kind": d.Kind, "outcome": d.Outcome, "reasons": d.Reasons, "evidence": d.Evidence})
	}

	var doc map[string]any
	if termsHash != nil {
		doc = map[string]any{"schema_version": contracts.OrderProposal, "proposal_id": proposalID, "intent_id": req.IntentID, "created_at": utc(now),
			"status": status, "terms": terms, "terms_hash": *termsHash, "canonicalization": canon.Scheme,
			"fee_estimate":        map[string]any{"total_paise": feeTotal, "components": feeComponents, "is_estimate": true},
			"notional_paise":      notional,
			"market_snapshot_ref": snapRef, "decisions": decisionDocs, "rejection_reasons": []string{}, "limitations": limitations}
		if err := contracts.ValidateValue(contracts.OrderProposal, doc); err != nil {
			return nil, fmt.Errorf("proposal does not satisfy its contract: %w", err)
		}
	} else {
		// A rejected preview never becomes an OrderProposal: it has no approvable terms and no terms hash.
		doc = map[string]any{"schema_version": "platform.rejected_preview/v1", "proposal_id": proposalID, "intent_id": req.IntentID, "created_at": utc(now),
			"status": status, "requested": req, "resolved_listing_id": inst.ListingID, "decisions": decisionDocs,
			"rejection_reasons": rejection, "limitations": limitations, "market_snapshot_ref": snapRef}
	}

	out := &Proposal{ProposalID: proposalID, WorkspaceID: p.WorkspaceID, OwnerID: p.UserID, AccountRef: acct.Ref, Status: status,
		TermsHash: termsHash, CorrelationID: correlation, CreatedAt: now}
	if termsHash != nil {
		exp := now.Add(time.Duration(risk.ProposalTTLSeconds) * time.Second)
		out.ExpiresAt = &exp
	}
	out.Doc, _ = json.Marshal(doc)
	var replaces *string
	if req.ReplacesOrderID != "" {
		replaces = &req.ReplacesOrderID
		out.ReplacesOrderID = replaces
	}
	if nativeGate != nil {
		out.NativeGate, _ = json.Marshal(nativeGate)
	}
	err = s.inTx(ctx, func(tx pgx.Tx) error {
		if _, err := tx.Exec(ctx, `INSERT INTO workflow.proposals (proposal_id, workspace_id, owner_id, account_ref, mode, status, terms_hash, doc, native_gate, correlation_id, created_at, expires_at, replaces_order_id)
			VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13)`, out.ProposalID, out.WorkspaceID, out.OwnerID, out.AccountRef, string(s.Mode), status,
			termsHash, doc, nativeGate, correlation, now, out.ExpiresAt, replaces); err != nil {
			var pg *pgconn.PgError
			if errors.As(err, &pg) && pg.ConstraintName == "proposals_one_live_replacement" {
				return apiErr(409, "REPLACEMENT_EXISTS", "this order already has a live replacement proposal")
			}
			return err
		}
		evType, outcome := "proposal.created", "ok"
		if status == "REJECTED" {
			evType, outcome = "proposal.rejected", "denied"
		}
		if err := s.emit(ctx, tx, p.WorkspaceID, evType, correlation, now, "coordinator", map[string]any{"proposal_id": proposalID, "status": status,
			"account_ref": acct.Ref, "listing_id": inst.ListingID, "rejection_reasons": rejection}); err != nil {
			return err
		}
		return s.audit(ctx, tx, p.WorkspaceID, correlation, p.UserID, "proposal.preview", outcome, now, map[string]any{"proposal_id": proposalID,
			"account_alias": acct.Alias, "listing_id": inst.ListingID, "side": req.Side, "quantity": req.Quantity, "limit_paise": req.LimitPaise,
			"terms_hash": termsHash, "rejection_reasons": rejection})
	})
	if err != nil {
		return nil, err
	}
	if status == "REJECTED" {
		return out, &APIError{Status: 422, Code: "PROPOSAL_REJECTED", Message: "the proposal failed deterministic checks", Detail: map[string]any{"proposal_id": proposalID, "reasons": rejection}}
	}
	return out, nil
}

func refOr(q Quote, side string, fallback int64) int64 {
	ref := q.AskPaise
	if side == "SELL" {
		ref = q.BidPaise
	}
	if ref != nil {
		return *ref
	}
	return fallback
}

func contains(list []string, v string) bool {
	for _, x := range list {
		if x == v {
			return true
		}
	}
	return false
}

func orDash(s string) string {
	if s == "" {
		return "(none)"
	}
	return s
}

// routeDecision asks the router whether the account's broker and the chosen
// venue are eligible, and records the explainable ranking. It never executes.
func (s *Service) routeDecision(ctx context.Context, p Principal, acct account, inst instrumentRef, terms Terms, now time.Time, cashAvailable int64) (Decision, error) {
	// Offer the router every venue this security has a quote on, so the ranking is a real comparison.
	rows, err := s.DB.Query(ctx, "SELECT DISTINCT listing_id FROM reference.quotes WHERE listing_id LIKE $1", "%:"+inst.Symbol)
	if err != nil {
		return Decision{}, err
	}
	var listings []string
	for rows.Next() {
		var l string
		if err := rows.Scan(&l); err != nil {
			rows.Close()
			return Decision{}, err
		}
		listings = append(listings, l)
	}
	rows.Close()
	snaps := []any{}
	for _, l := range listings {
		doc, _, err := s.Snapshot(ctx, s.DB, l, now)
		if err != nil {
			return Decision{}, err
		}
		snaps = append(snaps, doc)
	}
	var res struct {
		Status   string `json:"status"`
		Selected *struct {
			Broker    string `json:"broker"`
			Exchange  string `json:"exchange"`
			ListingID string `json:"listing_id"`
		} `json:"selected"`
		Ranked []struct {
			Broker    string `json:"broker"`
			Exchange  string `json:"exchange"`
			ListingID string `json:"listing_id"`
			Eligible  bool   `json:"eligible"`
			Reasons   []struct {
				Code    string `json:"code"`
				Message string `json:"message"`
			} `json:"reasons"`
		} `json:"ranked"`
	}
	ev, err := s.Ad.Call(ctx, cRouter, "route", map[string]any{
		"as_of": utc(now),
		"order": map[string]any{"account_refs": []string{acct.Ref}, "side": terms.Side, "quantity": terms.Quantity, "limit_paise": terms.LimitPaise,
			"security": map[string]any{"isin": inst.ISIN, "symbol": inst.Symbol}},
		"snapshots": snaps,
		"funds":     []any{map[string]any{"account_ref": acct.Ref, "broker": acct.Broker, "available_paise": cashAvailable}},
	}, &res)
	if err != nil {
		return Decision{}, err
	}
	d := Decision{Kind: "route", Outcome: "deny", blocking: true, Evidence: evidenceRef(ev), Reasons: []string{}}
	chosen := false
	for _, r := range res.Ranked {
		if r.Broker == acct.Broker && r.ListingID == terms.ListingID {
			chosen = true
			if r.Eligible {
				d.Outcome = "pass"
			} else {
				var why []string
				for _, x := range r.Reasons {
					why = append(why, x.Code+" "+x.Message)
				}
				d.Reasons = append(d.Reasons, fmt.Sprintf("%s on %s is not an eligible route: %s", r.Broker, r.Exchange, strings.Join(why, "; ")))
			}
		}
	}
	if !chosen {
		d.Reasons = append(d.Reasons, "the router did not consider the chosen broker and venue; status "+res.Status)
	}
	return d, nil
}

// portfolioDocs returns one PortfolioSnapshot/v1 per account of the workspace
// for the consolidated risk view: the paper book for paper accounts, and the
// latest broker read snapshot for read-only accounts. An account with a live
// read grant but no snapshot is reported as missing, never as empty.
func (s *Service) portfolioDocs(ctx context.Context, workspace string, now time.Time) (docs []any, missing []string, err error) {
	rows, err := s.DB.Query(ctx, "SELECT account_ref, broker, paper_execution FROM identity.accounts WHERE workspace_id=$1 ORDER BY account_ref", workspace)
	if err != nil {
		return nil, nil, err
	}
	type acc struct {
		ref, broker string
		paper       bool
	}
	var accts []acc
	for rows.Next() {
		var a acc
		if err := rows.Scan(&a.ref, &a.broker, &a.paper); err != nil {
			rows.Close()
			return nil, nil, err
		}
		accts = append(accts, a)
	}
	rows.Close()
	for _, a := range accts {
		if _, why, err := s.activeGrant(ctx, s.DB, a.ref, workspace, "holdings.read", now); err != nil {
			return nil, nil, err
		} else if why != "" {
			continue // no live read grant: the account is outside the workspace's consolidated view
		}
		if a.paper {
			doc, err := s.paperSnapshot(ctx, workspace, a.ref, a.broker, now)
			if err != nil {
				return nil, nil, err
			}
			docs = append(docs, doc)
			continue
		}
		var raw []byte
		err := s.DB.QueryRow(ctx, "SELECT doc FROM analytics.portfolio_snapshots WHERE account_ref=$1 ORDER BY as_of DESC LIMIT 1", a.ref).Scan(&raw)
		if errors.Is(err, pgx.ErrNoRows) {
			missing = append(missing, a.ref+" (no broker snapshot)")
			continue
		}
		if err != nil {
			return nil, nil, err
		}
		var doc map[string]any
		dec := json.NewDecoder(bytesReader(raw))
		dec.UseNumber()
		if err := dec.Decode(&doc); err != nil {
			return nil, nil, err
		}
		docs = append(docs, doc)
	}
	return docs, missing, nil
}

// paperSnapshot renders the paper book of one account as a PortfolioSnapshot/v1.
func (s *Service) paperSnapshot(ctx context.Context, workspace, ref, broker string, now time.Time) (map[string]any, error) {
	var cash, reserved int64
	if err := s.DB.QueryRow(ctx, `SELECT a.cash_paise, COALESCE((SELECT SUM(reserved_paise) FROM workflow.reservations r WHERE r.account_ref=a.account_ref AND r.status='open'),0)
		FROM ledger.paper_accounts a WHERE a.account_ref=$1`, ref).Scan(&cash, &reserved); err != nil {
		return nil, err
	}
	rows, err := s.DB.Query(ctx, "SELECT listing_id, quantity FROM ledger.paper_positions WHERE account_ref=$1 AND quantity > 0 ORDER BY listing_id", ref)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	holdings := []any{}
	for rows.Next() {
		var l string
		var q int64
		if err := rows.Scan(&l, &q); err != nil {
			return nil, err
		}
		holdings = append(holdings, map[string]any{"listing_id": l, "isin": s.isinFor(l), "quantity": q, "free_quantity": q, "pledged_quantity": 0,
			"avg_cost_paise": nil, "cost_basis_available": false})
	}
	doc := map[string]any{"schema_version": contracts.PortfolioSnapshot, "snapshot_id": newID("pfs"), "mode": string(s.Mode), "workspace_id": workspace,
		"account_ref": ref, "broker": broker, "as_of": utc(now), "cash": map[string]any{"available_paise": cash - reserved, "reserved_paise": reserved},
		"holdings": holdings, "positions": []any{}, "coverage": map[string]any{"complete": true, "missing": []string{}},
		"source": map[string]any{"component": cPaper, "broker": nil, "native_schema": nil}, "data_rights": "synthetic"}
	return doc, contracts.ValidateValue(contracts.PortfolioSnapshot, doc)
}

// isinFor maps a scenario listing id to its ISIN via the scenario's securities (by symbol), or nil.
func (s *Service) isinFor(listingID string) any {
	sym := listingID[strings.LastIndex(listingID, ":")+1:]
	for _, sec := range s.Sc.Securities {
		if sec.Symbol == sym {
			return sec.ISIN
		}
	}
	return nil
}

// crossBrokerDecision evaluates consolidated limits with the hypothetical order.
func (s *Service) crossBrokerDecision(ctx context.Context, p Principal, terms Terms, now time.Time) ([]Decision, error) {
	docs, missing, err := s.portfolioDocs(ctx, p.WorkspaceID, now)
	if err != nil {
		return nil, err
	}
	prices := []any{}
	rows, err := s.DB.Query(ctx, `SELECT DISTINCT ON (listing_id) listing_id, last_paise, received_at FROM reference.quotes
		WHERE last_paise IS NOT NULL ORDER BY listing_id, received_at DESC`)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var l string
		var last int64
		var at time.Time
		if err := rows.Scan(&l, &last, &at); err != nil {
			rows.Close()
			return nil, err
		}
		prices = append(prices, map[string]any{"listing_id": l, "last_paise": last, "as_of": utc(at)})
	}
	rows.Close()
	sectors := map[string]any{}
	for _, sec := range s.Sc.Securities {
		sectors[sec.ISIN] = sec.Sector
	}
	var res struct {
		Status      string            `json:"status"`
		NewBreaches []json.RawMessage `json:"new_breaches"`
		Post        *struct {
			Limits []struct {
				Name  string `json:"name"`
				State string `json:"state"`
			} `json:"limits"`
		} `json:"post"`
		Coverage struct {
			Complete bool     `json:"complete"`
			Missing  []string `json:"missing"`
		} `json:"coverage"`
	}
	ev, err := s.Ad.Call(ctx, cRisk, "assess", map[string]any{"as_of": utc(now), "portfolios": docs, "prices": prices, "sectors": sectors,
		"hypothetical_order": map[string]any{"account_ref": terms.AccountRef, "listing_id": terms.ListingID, "side": terms.Side,
			"quantity": terms.Quantity, "limit_paise": terms.LimitPaise}}, &res)
	if err != nil {
		return nil, err
	}
	missing = append(missing, res.Coverage.Missing...)
	var breaches, indeterminate []string
	if res.Post != nil {
		for _, l := range res.Post.Limits {
			if l.State == "INDETERMINATE" {
				indeterminate = append(indeterminate, l.Name)
			}
		}
	}
	for _, b := range res.NewBreaches {
		breaches = append(breaches, "the order would newly breach consolidated limit "+compact(b))
	}
	out := []Decision{{Kind: "risk", Outcome: "pass", blocking: true, Reasons: breaches, Evidence: evidenceRef(ev)}}
	if len(breaches) > 0 {
		out[0].Outcome = "deny"
	} else {
		out[0].Reasons = []string{}
	}
	if res.Status != "COMPLETE" || len(indeterminate) > 0 || len(missing) > 0 || !res.Coverage.Complete {
		why := fmt.Sprintf("consolidated cross-broker limits could not be fully evaluated (status %s; indeterminate: %s; missing coverage: %s)",
			res.Status, orDash(strings.Join(indeterminate, ", ")), orDash(strings.Join(missing, ", ")))
		d := Decision{Kind: "risk", Outcome: "unavailable", Evidence: evidenceRef(ev), blocking: s.Cfg.CrossBrokerCoverage == "required"}
		if d.blocking {
			d.Reasons = []string{why + "; an unevaluated limit is never treated as passed"}
		} else {
			d.Reasons = []string{why + "; shown for disclosure, evaluated over covered accounts only and NOT reported as passed"}
		}
		out = append(out, d)
	}
	return out, nil
}

func compact(raw json.RawMessage) string {
	var m map[string]any
	if json.Unmarshal(raw, &m) == nil {
		if n, ok := m["name"].(string); ok {
			return n
		}
	}
	s := string(raw)
	if len(s) > 160 {
		s = s[:160] + "…"
	}
	return s
}

func (s *Service) grantDoc(ctx context.Context, acct account, g grant) map[string]any {
	var revoked any
	if g.RevokedAt != nil {
		revoked = utc(*g.RevokedAt)
	}
	return map[string]any{"schema_version": contracts.AccountGrant, "grant_id": g.ID, "grant_version": g.Version, "workspace_id": acct.WorkspaceID,
		"owner_id": g.OwnerID, "mode": string(s.Mode), "broker": acct.Broker, "account_ref": acct.Ref, "account_alias": acct.Alias,
		"capabilities": g.Capabilities, "issued_at": utc(g.IssuedAt), "expires_at": utc(g.ExpiresAt), "revoked_at": revoked}
}

// complianceDecision evaluates the order against the compliance engine with dispatch disabled.
func (s *Service) complianceDecision(ctx context.Context, acct account, inst instrumentRef, terms Terms, g grant, rq Quote, now time.Time) (Decision, error) {
	observed := utc(rq.ReceivedAt)
	if rq.SourceTime != nil {
		observed = utc(*rq.SourceTime)
	}
	var res struct {
		Decision string `json:"decision"`
		Reasons  []struct {
			Code    string `json:"code"`
			Message string `json:"message"`
		} `json:"reasons"`
		PolicyVersionID string `json:"policy_version_id"`
	}
	ev, err := s.Ad.Call(ctx, cCompliance, "evaluate", map[string]any{"as_of": utc(now),
		"order": map[string]any{"order_ref": newID("chk"), "account_ref": acct.Ref, "broker": acct.Broker, "listing_id": terms.ListingID,
			"exchange": inst.Exchange, "side": terms.Side, "quantity": terms.Quantity, "limit_paise": terms.LimitPaise,
			"order_type": terms.OrderType, "product": terms.Product},
		"quote_observed_at": observed, "grant": s.grantDoc(ctx, acct, g)}, &res)
	if err != nil {
		return Decision{}, err
	}
	d := Decision{Kind: "compliance", Outcome: "pass", blocking: true, Reasons: []string{}, Evidence: evidenceRef(ev)}
	if res.Decision != "ALLOW" {
		d.Outcome = "deny"
		for _, r := range res.Reasons {
			d.Reasons = append(d.Reasons, r.Code+": "+r.Message)
		}
		if len(d.Reasons) == 0 {
			d.Reasons = []string{"compliance engine returned " + orDash(res.Decision)}
		}
	}
	return d, nil
}

// GetProposal returns a proposal in the caller's workspace, expiring it first if its deadline has passed.
func (s *Service) GetProposal(ctx context.Context, p Principal, id string) (*Proposal, error) {
	now, err := s.Now(ctx)
	if err != nil {
		return nil, err
	}
	var out *Proposal
	err = s.inTx(ctx, func(tx pgx.Tx) error {
		out, err = s.loadProposal(ctx, tx, p.WorkspaceID, id, now, false)
		return err
	})
	return out, err
}

// loadProposal reads (and optionally locks) a proposal, moving it to EXPIRED when its deadline has passed.
func (s *Service) loadProposal(ctx context.Context, tx pgx.Tx, workspace, id string, now time.Time, lock bool) (*Proposal, error) {
	q := `SELECT proposal_id, workspace_id, owner_id, account_ref, status, terms_hash, doc, native_gate, correlation_id, created_at, expires_at, replaces_order_id
		FROM workflow.proposals WHERE proposal_id=$1`
	if lock {
		q += " FOR UPDATE"
	}
	var pr Proposal
	var doc, gate []byte
	err := tx.QueryRow(ctx, q, id).Scan(&pr.ProposalID, &pr.WorkspaceID, &pr.OwnerID, &pr.AccountRef, &pr.Status, &pr.TermsHash, &doc, &gate,
		&pr.CorrelationID, &pr.CreatedAt, &pr.ExpiresAt, &pr.ReplacesOrderID)
	if errors.Is(err, pgx.ErrNoRows) || (err == nil && pr.WorkspaceID != workspace) {
		return nil, errNotFound
	}
	if err != nil {
		return nil, err
	}
	pr.Doc, pr.NativeGate, pr.CreatedAt = doc, gate, pr.CreatedAt.UTC()
	if pr.ExpiresAt != nil {
		u := pr.ExpiresAt.UTC()
		pr.ExpiresAt = &u
	}
	if (pr.Status == "AWAITING_APPROVAL" || pr.Status == "APPROVED") && pr.ExpiresAt != nil && !now.Before(*pr.ExpiresAt) {
		pr.Status = "EXPIRED"
		if _, err := tx.Exec(ctx, "UPDATE workflow.proposals SET status='EXPIRED', doc = jsonb_set(doc, '{status}', '\"EXPIRED\"') WHERE proposal_id=$1", id); err != nil {
			return nil, err
		}
		if err := s.emit(ctx, tx, workspace, "proposal.expired", pr.CorrelationID, now, "coordinator", map[string]any{"proposal_id": id}); err != nil {
			return nil, err
		}
		if m, err := toMap(json.RawMessage(pr.Doc)); err == nil {
			m["status"] = "EXPIRED"
			pr.Doc, _ = json.Marshal(m)
		}
	}
	return &pr, nil
}
