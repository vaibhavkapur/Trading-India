package coordinator

import (
	"context"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/money"
)

// ReconcileRequest controls a post-trade reconciliation run. The "statement"
// in fixture mode is synthetic: it is generated from the simulated fills, and
// may be deliberately perturbed to exercise the exception path. A perturbed
// statement is labelled as such in every case it produces.
type ReconcileRequest struct {
	// PerturbChargePaise adds this many paise to the first charge line of the first statement line.
	PerturbChargePaise int64 `json:"perturb_charge_paise,omitempty"`
	// OmitLastTrade leaves the last trade out of the statement.
	OmitLastTrade bool `json:"omit_last_trade,omitempty"`
}

// RunReconciliation matches the workspace's simulated fills against a
// synthetic contract note using trade-settlement-reconciliation, and stores
// each break as a ReconciliationCase/v1. Nothing is corrected.
func (s *Service) RunReconciliation(ctx context.Context, p Principal, req ReconcileRequest) (map[string]any, error) {
	if !p.Has("operator") && !p.Has("owner") {
		return nil, apiErr(403, "FORBIDDEN", "only an owner or operator can run reconciliation")
	}
	now, err := s.Now(ctx)
	if err != nil {
		return nil, err
	}
	if err := s.SyncPaper(ctx); err != nil {
		return nil, apiErr(503, "PAPER_PLATFORM_UNAVAILABLE", "%v", err)
	}
	// Actual simulated charges come from the matcher's own fill records.
	var raw struct {
		Fills []map[string]any `json:"fills"`
	}
	if _, err := s.Ad.Call(ctx, cPaper, "state", map[string]any{}, &raw); err != nil {
		return nil, apiErr(503, "PAPER_PLATFORM_UNAVAILABLE", "%v", err)
	}
	chargesBy := map[string][]any{}
	for _, f := range raw.Fills {
		id, _ := f["execution_id"].(string)
		ch, _ := f["charges"].(map[string]any)
		keys := make([]string, 0, len(ch))
		for k := range ch {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		lines := []any{}
		for _, k := range keys {
			n, ok := ch[k].(json.Number)
			if !ok || !strings.HasSuffix(k, "_paise") || k == "total_paise" {
				continue
			}
			micro, err := money.Paise(num(n)).ToMicro()
			if err != nil {
				return nil, err
			}
			lines = append(lines, map[string]any{"name": strings.TrimSuffix(k, "_paise"), "amount_micro_inr": micro.String()})
		}
		chargesBy[id] = lines
	}
	rows, err := s.DB.Query(ctx, `SELECT f.execution_id, f.order_id, o.account_ref, o.broker, o.listing_id, o.side, f.quantity, f.price_paise, f.executed_at
		FROM workflow.fill_refs f JOIN workflow.orders o USING (order_id) WHERE o.workspace_id=$1 ORDER BY f.executed_at, f.execution_id`, p.WorkspaceID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	type key struct{ broker, account string }
	var trades []any
	notes := map[key][]any{}
	var keys []key
	for rows.Next() {
		var exec, order, account, broker, listing, side string
		var qty, price int64
		var at time.Time
		if err := rows.Scan(&exec, &order, &account, &broker, &listing, &side, &qty, &price, &at); err != nil {
			return nil, err
		}
		ch := chargesBy[exec]
		if ch == nil {
			ch = []any{}
		}
		trades = append(trades, map[string]any{"trade_id": exec, "order_id": order, "account_ref": account, "broker": broker, "listing_id": listing,
			"side": side, "quantity": qty, "price_paise": price, "executed_at": utc(at), "charges": ch})
		micro, err := money.Paise(price).ToMicro()
		if err != nil {
			return nil, err
		}
		k := key{broker, account}
		if _, ok := notes[k]; !ok {
			keys = append(keys, k)
		}
		copied := make([]any, len(ch))
		for i, c := range ch {
			m := c.(map[string]any)
			copied[i] = map[string]any{"name": m["name"], "amount_micro_inr": m["amount_micro_inr"]}
		}
		notes[k] = append(notes[k], map[string]any{"trade_id": exec, "listing_id": listing, "side": side, "quantity": qty,
			"price_micro_inr": micro.String(), "charges": copied})
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(trades) == 0 {
		return nil, apiErr(422, "NOTHING_TO_RECONCILE", "the workspace has no simulated fills yet")
	}
	perturbed := []string{}
	if req.OmitLastTrade {
		k := keys[len(keys)-1]
		notes[k] = notes[k][:len(notes[k])-1]
		perturbed = append(perturbed, "last trade omitted from the synthetic statement")
	}
	if req.PerturbChargePaise != 0 {
		for _, k := range keys {
			if len(notes[k]) == 0 {
				continue
			}
			line := notes[k][0].(map[string]any)
			chs := line["charges"].([]any)
			if len(chs) == 0 {
				continue
			}
			c := chs[0].(map[string]any)
			cur, err := money.ParseMicro(c["amount_micro_inr"].(string))
			if err != nil {
				return nil, err
			}
			c["amount_micro_inr"] = (cur + money.Micro(req.PerturbChargePaise*money.MicroPerPaise)).String()
			perturbed = append(perturbed, fmt.Sprintf("charge %v on the first statement line changed by %d paise", c["name"], req.PerturbChargePaise))
			break
		}
	}
	var noteDocs []any
	for i, k := range keys {
		if len(notes[k]) == 0 {
			continue
		}
		noteDocs = append(noteDocs, map[string]any{"contract_note_no": fmt.Sprintf("SYN-CN-%s-%02d", strings.ToUpper(k.broker), i+1), "broker": k.broker,
			"account_ref": k.account, "trade_date": s.Sc.Manifest.MarketDate, "lines": notes[k]})
	}
	if noteDocs == nil {
		noteDocs = []any{}
	}
	var res struct {
		Result struct {
			Matched []json.RawMessage `json:"matched"`
			Cases   []json.RawMessage `json:"cases"`
			Summary json.RawMessage   `json:"summary"`
		} `json:"result"`
		Manifest json.RawMessage `json:"manifest"`
	}
	ev, err := s.Ad.Call(ctx, cRecon, "reconcile", map[string]any{"as_of_date": s.Sc.Manifest.MarketDate, "trades": trades, "contract_notes": noteDocs,
		"cash_ledger": []any{}, "workspace_id": p.WorkspaceID}, &res)
	if err != nil {
		return nil, apiErr(503, "RECONCILIATION_UNAVAILABLE", "%v", err)
	}
	stored := 0
	err = s.inTx(ctx, func(tx pgx.Tx) error {
		for _, c := range res.Result.Cases {
			if err := contracts.ValidateAs(contracts.ReconciliationCase, c); err != nil {
				return fmt.Errorf("reconciliation case rejected: %w", err)
			}
			doc, err := toMap(c)
			if err != nil {
				return err
			}
			if doc["workspace_id"] != p.WorkspaceID || s.Mode.Check(fmt.Sprint(doc["mode"])) != nil {
				return fmt.Errorf("reconciliation case %v is outside this workspace or mode", doc["case_id"])
			}
			evd, _ := doc["evidence"].(map[string]any)
			if evd != nil {
				evd["statement"] = "synthetic statement generated by the flagship from simulated fills"
				if len(perturbed) > 0 {
					evd["statement_perturbation"] = perturbed
				}
			}
			tag, err := tx.Exec(ctx, `INSERT INTO operations.reconciliation_cases (case_id, workspace_id, doc, status, opened_at) VALUES ($1,$2,$3,'open',$4)
				ON CONFLICT (case_id) DO NOTHING`, doc["case_id"], p.WorkspaceID, doc, now)
			if err != nil {
				return err
			}
			if tag.RowsAffected() == 1 {
				stored++
				if err := s.emit(ctx, tx, p.WorkspaceID, "reconciliation.case", fmt.Sprint(doc["case_id"]), now, cRecon,
					map[string]any{"case_id": doc["case_id"], "category": doc["category"], "severity": doc["severity"]}); err != nil {
					return err
				}
			}
		}
		return s.audit(ctx, tx, p.WorkspaceID, "reconciliation", p.UserID, "reconciliation.run", "ok", now, map[string]any{"trades": len(trades),
			"matched": len(res.Result.Matched), "cases": len(res.Result.Cases), "output_hash": ev.OutputHash, "perturbation": perturbed})
	})
	if err != nil {
		return nil, err
	}
	return map[string]any{"trades": len(trades), "matched": len(res.Result.Matched), "cases": res.Result.Cases, "new_cases": stored,
		"summary": res.Result.Summary, "manifest": res.Manifest, "statement": "synthetic", "perturbation": perturbed, "evidence": evidenceRef(ev)}, nil
}
