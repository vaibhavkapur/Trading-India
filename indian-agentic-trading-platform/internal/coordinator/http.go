package coordinator

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/adapter"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/registry"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/svcauth"
)

// Handler returns the coordinator's internal API. It is bound to loopback and
// every request must be signed by a flagship service (the BFF, the
// orchestrator or the worker). Services other than the BFF are restricted to
// read routes: the orchestrator cannot approve, submit, cancel or operate
// controls even if its code were made to try.
func (s *Service) Handler(secret []byte, root string) http.Handler {
	mux := http.NewServeMux()
	type handler func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error)
	route := func(pattern string, write bool, h handler) {
		mux.HandleFunc(pattern, func(w http.ResponseWriter, r *http.Request) {
			var p Principal
			service, body, err := svcauth.Verify(r, secret, &p)
			if err != nil || p.UserID == "" || p.WorkspaceID == "" {
				writeJSON(w, 401, map[string]any{"error": &APIError{Code: "UNAUTHENTICATED", Message: "request is not signed by a trusted flagship service"}})
				return
			}
			if write && service != "bff" {
				writeJSON(w, 403, map[string]any{"error": &APIError{Code: "FORBIDDEN", Message: "service " + service + " has read-only access to the coordinator"}})
				return
			}
			res, status, err := h(r.Context(), p, r, body)
			var ae *APIError
			switch {
			case errors.As(err, &ae):
				out := map[string]any{"error": ae}
				if res != nil {
					out["result"] = res
				}
				writeJSON(w, ae.Status, out)
			case err != nil:
				s.Log.Error("internal error", "path", r.URL.Path, "err", err)
				code := 500
				if adapter.IsUncertain(err) && adapter.Code(err) != "" {
					code = 503
				}
				writeJSON(w, code, map[string]any{"error": &APIError{Code: "UNAVAILABLE", Message: err.Error()}})
			default:
				if status == 0 {
					status = 200
				}
				if raw, ok := res.(json.RawMessage); ok {
					w.Header().Set("Content-Type", "application/json")
					w.WriteHeader(status)
					_, _ = w.Write(raw)
					return
				}
				writeJSON(w, status, res)
			}
		})
	}
	decode := func(body []byte, dst any) error {
		dec := json.NewDecoder(bytesReader(body))
		dec.DisallowUnknownFields()
		if err := dec.Decode(dst); err != nil {
			return apiErr(400, "INVALID_INPUT", "malformed request body: %v", err)
		}
		return nil
	}
	idem := func(r *http.Request) string { return r.Header.Get("Idempotency-Key") }

	route("GET /internal/v1/status", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		plat, err := s.platform(ctx, s.DB)
		if err != nil {
			return nil, 0, err
		}
		ledger, err := s.LedgerCheck(ctx)
		if err != nil {
			return nil, 0, err
		}
		out := map[string]any{"mode": plat.Mode, "live_execution": "not implemented", "scenario_id": plat.ScenarioID, "scenario_hash": plat.ScenarioHash,
			"virtual_now": utc(plat.VirtualNow), "market_date": s.Sc.Manifest.MarketDate, "market_cursor": plat.MarketCursor,
			"kill_switch":     map[string]any{"active": plat.KillSwitch, "reason": plat.KillReason, "changed_at": plat.KillChangedAt},
			"policy_revision": plat.PolicyRevision, "fee_revision": plat.FeeRevision, "cross_broker_coverage_policy": s.Cfg.CrossBrokerCoverage,
			"ledger": ledger, "data_rights": "synthetic"}
		if raw, err := os.ReadFile(filepath.Join(root, "component-lock.json")); err == nil {
			var lock struct {
				SourceRevision string `json:"source_revision"`
				Components     []struct {
					Number int    `json:"number"`
					Name   string `json:"name"`
					Phase  string `json:"phase"`
					Status string `json:"status"`
				} `json:"components"`
			}
			if json.Unmarshal(raw, &lock) == nil {
				counts := map[string]int{}
				for _, c := range lock.Components {
					counts[c.Status]++
				}
				out["components"] = map[string]any{"source_revision": lock.SourceRevision, "counts": counts, "integrated": counts[registry.Integrated],
					"total": len(lock.Components), "items": lock.Components}
			}
		}
		if ex, ok := s.Ad.(*adapter.Exec); ok {
			out["adapter_calls"] = ex.Stats()
		}
		var outbox, unknown, openRes int64
		_ = s.DB.QueryRow(ctx, "SELECT count(*) FROM workflow.outbox WHERE state IN ('pending','dispatching','uncertain','blocked')").Scan(&outbox)
		_ = s.DB.QueryRow(ctx, "SELECT count(*) FROM workflow.orders WHERE state='UNKNOWN' AND workspace_id=$1", p.WorkspaceID).Scan(&unknown)
		_ = s.DB.QueryRow(ctx, "SELECT count(*) FROM workflow.reservations r JOIN identity.accounts a USING (account_ref) WHERE r.status='open' AND a.workspace_id=$1", p.WorkspaceID).Scan(&openRes)
		out["queues"] = map[string]any{"outbox_depth": outbox, "unknown_orders": unknown, "open_reservations": openRes}
		return out, 0, nil
	})

	route("GET /internal/v1/instruments", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		q := r.URL.Query()
		req := map[string]any{"as_of": q.Get("as_of")}
		if req["as_of"] == "" {
			req["as_of"] = s.Sc.Manifest.MarketDate
		}
		for _, k := range []string{"symbol", "exchange", "listing_id", "broker", "token"} {
			if v := q.Get(k); v != "" {
				req[k] = v
			}
		}
		var res map[string]any
		if _, err := s.Ad.Call(ctx, cInstrument, "resolve", req, &res); err != nil {
			var ae *adapter.Error
			errors.As(err, &ae)
			switch adapter.Code(err) {
			case "AMBIGUOUS":
				var native map[string]any
				_ = json.Unmarshal(ae.Native, &native)
				return nil, 0, &APIError{Status: 409, Code: "AMBIGUOUS_INSTRUMENT", Message: "more than one listing matches; choose one", Detail: native}
			case "NOT_FOUND":
				return nil, 0, apiErr(404, "NOT_FOUND", "%s", ae.Message)
			case "INVALID_INPUT", "UNSUPPORTED":
				return nil, 0, apiErr(400, "INVALID_INPUT", "%s", ae.Message)
			}
			return nil, 0, apiErr(503, "INSTRUMENT_SERVICE_UNAVAILABLE", "%v", err)
		}
		return res, 0, nil
	})

	route("GET /internal/v1/quotes", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		now, err := s.Now(ctx)
		if err != nil {
			return nil, 0, err
		}
		// Quotes are readable only by a principal with at least one live quotes.read grant.
		conns, err := s.Connections(ctx, p)
		if err != nil {
			return nil, 0, err
		}
		entitled := false
		for _, c := range conns {
			caps, _ := c["capabilities"].([]string)
			entitled = entitled || (c["status"] == "active" && contains(caps, "quotes.read"))
		}
		if !entitled {
			return nil, 0, apiErr(403, "GRANT_INVALID", "no live grant in this workspace includes quotes.read")
		}
		var listings []string
		if l := r.URL.Query().Get("listing_id"); l != "" {
			listings = []string{l}
		} else {
			rows, err := s.DB.Query(ctx, "SELECT DISTINCT listing_id FROM reference.quotes ORDER BY listing_id")
			if err != nil {
				return nil, 0, err
			}
			for rows.Next() {
				var l string
				_ = rows.Scan(&l)
				listings = append(listings, l)
			}
			rows.Close()
		}
		snaps := []any{}
		for _, l := range listings {
			doc, _, err := s.Snapshot(ctx, s.DB, l, now)
			if err != nil {
				return nil, 0, err
			}
			snaps = append(snaps, doc)
		}
		return map[string]any{"as_of": utc(now), "snapshots": snaps}, 0, nil
	})

	route("GET /internal/v1/connections", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		c, err := s.Connections(ctx, p)
		return map[string]any{"connections": c}, 0, err
	})
	route("POST /internal/v1/connections/{account}/revoke", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req struct {
			Reason string `json:"reason"`
		}
		if err := decode(body, &req); err != nil {
			return nil, 0, err
		}
		res, err := s.RevokeGrant(ctx, p, r.PathValue("account"), req.Reason)
		return res, 0, err
	})
	route("POST /internal/v1/portfolios/refresh", true, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		res, err := s.RefreshPortfolios(ctx, p)
		return map[string]any{"accounts": res}, 0, err
	})
	route("GET /internal/v1/portfolios/{id}", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		if r.PathValue("id") == "consolidated" {
			res, err := s.ConsolidatedRisk(ctx, p)
			return res, 0, err
		}
		res, err := s.Portfolio(ctx, p, r.PathValue("id"))
		return res, 0, err
	})

	route("POST /internal/v1/proposals", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req PreviewRequest
		if err := decode(body, &req); err != nil {
			return nil, 0, err
		}
		pr, err := s.Preview(ctx, p, req)
		if pr != nil && err == nil {
			return pr, 201, nil
		}
		return pr, 0, err
	})
	route("GET /internal/v1/proposals", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		rows, err := jsonRows(ctx, s.DB, `SELECT jsonb_build_object('proposal_id', proposal_id, 'status', status, 'account_ref', account_ref, 'terms_hash', terms_hash,
			'created_at', created_at, 'expires_at', expires_at, 'correlation_id', correlation_id, 'replaces_order_id', replaces_order_id, 'proposal', doc)
			FROM workflow.proposals WHERE workspace_id=$1 ORDER BY created_at DESC, proposal_id LIMIT 100`, p.WorkspaceID)
		return map[string]any{"proposals": rows}, 0, err
	})
	route("GET /internal/v1/proposals/{id}", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		pr, err := s.GetProposal(ctx, p, r.PathValue("id"))
		return pr, 0, err
	})
	route("POST /internal/v1/proposals/{id}/approve", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req struct {
			TermsHash string `json:"terms_hash"`
		}
		if err := decode(body, &req); err != nil {
			return nil, 0, err
		}
		raw, status, err := s.Approve(ctx, p, r.PathValue("id"), req.TermsHash, idem(r))
		return raw, status, err
	})
	route("POST /internal/v1/orders", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req struct {
			ProposalID string `json:"proposal_id"`
			ApprovalID string `json:"approval_id"`
		}
		if err := decode(body, &req); err != nil {
			return nil, 0, err
		}
		raw, status, err := s.Submit(ctx, p, req.ProposalID, req.ApprovalID, idem(r))
		return raw, status, err
	})
	route("GET /internal/v1/orders", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		o, err := s.ListOrders(ctx, p)
		return map[string]any{"orders": o, "simulated": true}, 0, err
	})
	route("GET /internal/v1/orders/{id}", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		o, err := s.GetOrder(ctx, p, r.PathValue("id"))
		return o, 0, err
	})
	route("POST /internal/v1/orders/{id}/cancel", true, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		raw, status, err := s.Cancel(ctx, p, r.PathValue("id"), idem(r))
		return raw, status, err
	})

	route("POST /internal/v1/orders/{id}/replace", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req ReplaceRequest
		if err := decode(body, &req); err != nil {
			return nil, 0, err
		}
		pr, err := s.Replace(ctx, p, r.PathValue("id"), req)
		if pr != nil && err == nil {
			return pr, 201, nil
		}
		return pr, 0, err
	})

	route("GET /internal/v1/events", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		after, _ := strconv.ParseInt(r.URL.Query().Get("after"), 10, 64)
		evs, oldest, err := s.EventsAfter(ctx, p.WorkspaceID, after, 200)
		if err != nil {
			return nil, 0, err
		}
		// A cursor older than the retained window cannot be resumed: the client must take a fresh snapshot.
		resnapshot := after > 0 && oldest > 0 && after < oldest-1
		if evs == nil {
			evs = []map[string]any{}
		}
		return map[string]any{"events": evs, "oldest_cursor": oldest, "resnapshot_required": resnapshot}, 0, nil
	})
	route("GET /internal/v1/audit/{correlation}", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		t, err := s.AuditTrace(ctx, p, r.PathValue("correlation"))
		return t, 0, err
	})

	route("GET /internal/v1/research/templates", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		return map[string]any{"templates": Templates}, 0, nil
	})
	route("POST /internal/v1/research/runs", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req struct {
			TemplateID string         `json:"template_id"`
			Parameters map[string]any `json:"parameters"`
		}
		dec := json.NewDecoder(bytesReader(body))
		dec.UseNumber()
		dec.DisallowUnknownFields()
		if err := dec.Decode(&req); err != nil {
			return nil, 0, apiErr(400, "INVALID_INPUT", "malformed request body: %v", err)
		}
		res, err := s.SubmitResearch(ctx, p, req.TemplateID, req.Parameters)
		return res, 202, err
	})
	route("GET /internal/v1/research/runs", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		res, err := s.ListResearch(ctx, p)
		return map[string]any{"runs": res}, 0, err
	})
	route("GET /internal/v1/research/runs/{id}", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		res, err := s.GetResearch(ctx, p, r.PathValue("id"))
		return res, 0, err
	})
	route("POST /internal/v1/research/runs/{id}/cancel", true, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		res, err := s.CancelResearch(ctx, p, r.PathValue("id"))
		return res, 0, err
	})

	route("GET /internal/v1/reconciliation/cases", false, func(ctx context.Context, p Principal, r *http.Request, _ []byte) (any, int, error) {
		c, err := s.Cases(ctx, p)
		return map[string]any{"cases": c}, 0, err
	})
	route("POST /internal/v1/reconciliation/cases/{id}/review", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req struct {
			Note        string `json:"note"`
			Disposition string `json:"disposition"`
		}
		if err := decode(body, &req); err != nil {
			return nil, 0, err
		}
		raw, err := s.ReviewCase(ctx, p, r.PathValue("id"), req.Note, req.Disposition)
		return json.RawMessage(raw), 0, err
	})
	route("POST /internal/v1/reconciliation/runs", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req ReconcileRequest
		if len(strings.TrimSpace(string(body))) > 0 {
			if err := decode(body, &req); err != nil {
				return nil, 0, err
			}
		}
		res, err := s.RunReconciliation(ctx, p, req)
		return res, 0, err
	})

	route("POST /internal/v1/controls/kill-switch", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
		var req struct {
			Active bool   `json:"active"`
			Reason string `json:"reason"`
		}
		if err := decode(body, &req); err != nil {
			return nil, 0, err
		}
		raw, status, err := s.SetKillSwitch(ctx, p, req.Active, req.Reason, idem(r))
		return raw, status, err
	})

	// Fixture-only: drive the scenario clock. Not registered in any other mode.
	if s.Mode == "fixture" {
		route("POST /internal/v1/fixture/advance", true, func(ctx context.Context, p Principal, r *http.Request, body []byte) (any, int, error) {
			if !p.Has("operator") {
				return nil, 0, apiErr(403, "FORBIDDEN", "only an operator can drive the fixture clock")
			}
			var req struct {
				Events  int `json:"events"`
				Seconds int `json:"seconds"`
			}
			if err := decode(body, &req); err != nil {
				return nil, 0, err
			}
			if req.Events < 0 || req.Seconds < 0 || req.Events > 5000 || req.Seconds > 3600 || (req.Events == 0) == (req.Seconds == 0) {
				return nil, 0, apiErr(400, "INVALID_INPUT", "give exactly one of events (1-5000) or seconds (1-3600)")
			}
			var until *time.Time
			max := req.Events
			if req.Seconds > 0 {
				now, err := s.Now(ctx)
				if err != nil {
					return nil, 0, err
				}
				t := now.Add(time.Duration(req.Seconds) * time.Second)
				until, max = &t, 5000
			}
			res, err := s.Advance(ctx, max, until)
			if err != nil {
				return nil, 0, err
			}
			if _, err := s.DrainOutbox(ctx); err != nil {
				return res, 0, err
			}
			return res, 0, nil
		})
	}
	return mux
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}
