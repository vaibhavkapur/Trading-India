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
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

// Template is one allowlisted research job. There is no way to run anything
// that is not in this table: no arbitrary code, no generated strategy, no
// order. A template names one adapter op, the parameters it accepts and its
// time budget.
type Template struct {
	ID        string        `json:"template_id"`
	Title     string        `json:"title"`
	Group     string        `json:"group"`
	Component string        `json:"component"`
	Op        string        `json:"op"`
	Params    []string      `json:"parameters"`
	Timeout   time.Duration `json:"-"`
	TimeoutS  int           `json:"timeout_seconds"`
	// Scoped templates receive workspace data assembled by the coordinator; the caller cannot supply it.
	Scoped bool `json:"workspace_scoped"`
}

func tpl(id, title, group, component, op string, timeout time.Duration, scoped bool, params ...string) Template {
	return Template{ID: id, Title: title, Group: group, Component: component, Op: op, Params: params, Timeout: timeout, TimeoutS: int(timeout.Seconds()), Scoped: scoped}
}

// Templates is the research allowlist.
var Templates = []Template{
	tpl("research.company_brief", "Company brief from dated filings", "Research", "financial-research-agent", "brief", 60*time.Second, false, "symbol", "isin", "as_of", "period", "topic"),
	tpl("research.market_brief", "Market brief from dated bulletins", "Research", "market-intelligence-agent", "brief", 60*time.Second, false, "as_of", "watch"),
	tpl("portfolio.intelligence", "Cross-account holdings, overlap and P&L coverage", "Portfolio", "portfolio-intelligence-agent", "analyze", 60*time.Second, true),
	tpl("broker.benchmark", "Fixture broker API benchmark", "Operations", "broker-api-benchmark", "measure", 60*time.Second, false, "scenario"),
	tpl("equity.backtest", "Point-in-time cash-equity backtest", "Quant", "equity-backtesting-platform", "backtest", 180*time.Second, false,
		"strategy_id", "symbols", "start", "end", "seed", "initial_cash_paise"),
	tpl("pairs.walk_forward", "Walk-forward pairs with borrow feasibility", "Quant", "statistical-arbitrage-engine", "pairs", 300*time.Second, false,
		"symbols", "borrow_policy", "seed", "walk_forward"),
	tpl("factor.portfolio", "Point-in-time factor ranks and constrained portfolio", "Quant", "factor-investing-engine", "factor_portfolio", 300*time.Second, false,
		"signal_date", "top_n", "name_cap_bps", "sector_cap_bps", "turnover_cap_bps"),
	tpl("regime.detect", "Market regime scores", "Quant", "market-regime-detection", "regime", 120*time.Second, false, "as_of", "lookback_sessions", "faults"),
	tpl("venue.discrepancy", "NSE/BSE fee-adjusted price discrepancy report", "Microstructure", "nse-bse-price-monitor", "discrepancy", 60*time.Second, false,
		"symbol", "from", "to", "target_shares", "max_age_ms", "max_skew_ms", "nse_source", "bse_source", "faults"),
	tpl("microstructure.features", "Spread, midpoint, imbalance and arrival features", "Microstructure", "market-microstructure-lab", "features", 60*time.Second, false,
		"listing_id", "source_broker", "from", "to", "require_capability"),
	tpl("market.replay", "Deterministic tick replay with pause, resume and injected faults", "Microstructure", "tick-data-replay-engine", "replay", 60*time.Second, false,
		"axis", "pause_after", "resume", "faults"),
	tpl("options.chain", "NIFTY option chain, OI, quote quality and model Greeks", "Options", "options-intelligence-platform", "chain", 60*time.Second, false, "expiry"),
	tpl("options.strategy", "Hypothetical option legs: payoff and Greeks", "Options", "options-strategy-assistant", "analyze", 60*time.Second, false, "legs", "as_of"),
	tpl("options.margin", "Hypothetical basket margin estimate and hedges", "Options", "fo-margin-optimization", "margin", 60*time.Second, false, "legs", "constraint"),
	tpl("options.backtest", "Multi-leg options simulation with partial execution", "Options", "options-backtesting-engine", "backtest", 120*time.Second, false, "intents", "policy", "exit"),
	tpl("options.vol_surface", "Volatility surface build and diagnostics", "Options", "volatility-surface-engine", "surface", 180*time.Second, false, "model", "expiries"),
}

func template(id string) (Template, bool) {
	for _, t := range Templates {
		if t.ID == id {
			return t, true
		}
	}
	return Template{}, false
}

const maxQueuedPerWorkspace = 8

// maxReplayPage bounds how many schedule entries one market.replay run may deliver.
const maxReplayPage = 300

// SubmitResearch queues an allowlisted research job. Parameters are checked
// against the template's allowlist and size-bounded; anything else is refused.
func (s *Service) SubmitResearch(ctx context.Context, p Principal, templateID string, params map[string]any) (map[string]any, error) {
	t, ok := template(templateID)
	if !ok {
		return nil, apiErr(422, "UNKNOWN_TEMPLATE", "template %q is not in the research allowlist", templateID)
	}
	if params == nil {
		params = map[string]any{}
	}
	for k := range params {
		if !contains(t.Params, k) {
			return nil, apiErr(400, "INVALID_INPUT", "parameter %q is not accepted by %s (accepted: %v)", k, t.ID, t.Params)
		}
	}
	if t.ID == "market.replay" {
		// A whole-recording replay returns every tick; a research run stores its result, so one run is one bounded page.
		var v int64
		switch n := params["pause_after"].(type) {
		case json.Number:
			v, _ = n.Int64()
		case int:
			v = int64(n)
		case int64:
			v = n
		}
		if v < 1 || v > maxReplayPage {
			return nil, apiErr(400, "INVALID_INPUT", "market.replay needs pause_after between 1 and %d; continue with the returned cursor as `resume`", maxReplayPage)
		}
	}
	raw, err := canon.Marshal(params)
	if err != nil {
		return nil, apiErr(400, "INVALID_INPUT", "parameters must be integers, strings, booleans, arrays and objects (no floats): %v", err)
	}
	if len(raw) > 16<<10 {
		return nil, apiErr(400, "INVALID_INPUT", "parameters exceed 16 KiB")
	}
	var queued int
	if err := s.DB.QueryRow(ctx, "SELECT count(*) FROM analytics.research_jobs WHERE workspace_id=$1 AND status IN ('queued','running')", p.WorkspaceID).Scan(&queued); err != nil {
		return nil, err
	}
	if queued >= maxQueuedPerWorkspace {
		return nil, apiErr(429, "QUEUE_FULL", "the workspace already has %d research jobs queued or running", queued)
	}
	id := newID("run")
	if _, err := s.DB.Exec(ctx, `INSERT INTO analytics.research_jobs (run_id, workspace_id, user_id, template_id, parameters, status) VALUES ($1,$2,$3,$4,$5,'queued')`,
		id, p.WorkspaceID, p.UserID, t.ID, json.RawMessage(raw)); err != nil {
		return nil, err
	}
	return s.GetResearch(ctx, p, id)
}

// GetResearch returns one job in the caller's workspace.
func (s *Service) GetResearch(ctx context.Context, p Principal, id string) (map[string]any, error) {
	rows, err := s.researchRows(ctx, "run_id=$1 AND workspace_id=$2", id, p.WorkspaceID)
	if err != nil {
		return nil, err
	}
	if len(rows) == 0 {
		return nil, errNotFound
	}
	return rows[0], nil
}

// ListResearch returns the workspace's recent jobs (without result bodies).
func (s *Service) ListResearch(ctx context.Context, p Principal) ([]map[string]any, error) {
	rows, err := s.researchRows(ctx, "workspace_id=$1", p.WorkspaceID)
	for _, r := range rows {
		delete(r, "run")
	}
	return rows, err
}

func (s *Service) researchRows(ctx context.Context, where string, args ...any) ([]map[string]any, error) {
	rows, err := s.DB.Query(ctx, `SELECT run_id, template_id, parameters, status, cancel_requested, submitted_at, started_at, finished_at, runtime_ms, error, doc
		FROM analytics.research_jobs WHERE `+where+` ORDER BY submitted_at DESC LIMIT 100`, args...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []map[string]any{}
	for rows.Next() {
		var id, tid, status string
		var params, doc []byte
		var cancel bool
		var submitted time.Time
		var started, finished *time.Time
		var runtime *int64
		var errText *string
		if err := rows.Scan(&id, &tid, &params, &status, &cancel, &submitted, &started, &finished, &runtime, &errText, &doc); err != nil {
			return nil, err
		}
		t, _ := template(tid)
		m := map[string]any{"run_id": id, "template_id": tid, "title": t.Title, "group": t.Group, "component": t.Component,
			"parameters": json.RawMessage(params), "status": status, "cancel_requested": cancel, "submitted_at": submitted, "started_at": started,
			"finished_at": finished, "runtime_ms": runtime, "error": errText, "research_only": true}
		if doc != nil {
			m["run"] = json.RawMessage(doc)
		}
		out = append(out, m)
	}
	return out, rows.Err()
}

// CancelResearch cancels a queued job immediately and asks a running job to stop.
func (s *Service) CancelResearch(ctx context.Context, p Principal, id string) (map[string]any, error) {
	tag, err := s.DB.Exec(ctx, `UPDATE analytics.research_jobs SET cancel_requested=true,
			status = CASE WHEN status='queued' THEN 'cancelled' ELSE status END,
			finished_at = CASE WHEN status='queued' THEN now() ELSE finished_at END
		WHERE run_id=$1 AND workspace_id=$2 AND status IN ('queued','running')`, id, p.WorkspaceID)
	if err != nil {
		return nil, err
	}
	if tag.RowsAffected() == 0 {
		if _, err := s.GetResearch(ctx, p, id); err != nil {
			return nil, err
		}
		return nil, apiErr(409, "NOT_CANCELLABLE", "the job has already finished")
	}
	return s.GetResearch(ctx, p, id)
}

// RunResearchOnce claims and runs one queued job. It is called by the research
// worker, which holds no broker credential and no order path. A failed job is
// stored as failed with its error; no result is ever fabricated.
func (s *Service) RunResearchOnce(ctx context.Context, workerID string) (bool, error) {
	var id, workspace, user, tid string
	var params []byte
	err := s.inTx(ctx, func(tx pgx.Tx) error {
		err := tx.QueryRow(ctx, `SELECT run_id, workspace_id, user_id, template_id, parameters FROM analytics.research_jobs
			WHERE status='queued' ORDER BY submitted_at LIMIT 1 FOR UPDATE SKIP LOCKED`).Scan(&id, &workspace, &user, &tid, &params)
		if errors.Is(err, pgx.ErrNoRows) {
			id = ""
			return nil
		}
		if err != nil {
			return err
		}
		_, err = tx.Exec(ctx, "UPDATE analytics.research_jobs SET status='running', started_at=now(), lease_owner=$1 WHERE run_id=$2", workerID, id)
		return err
	})
	if err != nil || id == "" {
		return false, err
	}
	t, ok := template(tid)
	started := time.Now()
	now, _ := s.Now(ctx)
	fail := func(msg string) (bool, error) {
		_, err := s.DB.Exec(ctx, `UPDATE analytics.research_jobs SET status = CASE WHEN cancel_requested THEN 'cancelled' ELSE 'failed' END,
			error=$1, finished_at=now(), runtime_ms=$2 WHERE run_id=$3`, msg, time.Since(started).Milliseconds(), id)
		return true, err
	}
	if !ok {
		return fail("template is no longer in the allowlist")
	}
	req, err := toMap(json.RawMessage(params))
	if err != nil {
		return fail(err.Error())
	}
	if t.Scoped {
		if req, err = s.scopedParams(ctx, t, workspace, now); err != nil {
			return fail(err.Error())
		}
	}
	// The job is bounded by its template's time budget and stops early if cancellation is requested.
	jobCtx, cancel := context.WithTimeout(ctx, t.Timeout)
	defer cancel()
	go func() {
		tick := time.NewTicker(500 * time.Millisecond)
		defer tick.Stop()
		for {
			select {
			case <-jobCtx.Done():
				return
			case <-tick.C:
				var c bool
				if s.DB.QueryRow(jobCtx, "SELECT cancel_requested FROM analytics.research_jobs WHERE run_id=$1", id).Scan(&c) == nil && c {
					cancel()
					return
				}
			}
		}
	}()
	var res map[string]any
	ev, err := s.Ad.Call(jobCtx, t.Component, t.Op, req, &res)
	if err != nil {
		if jobCtx.Err() == context.DeadlineExceeded {
			return fail(fmt.Sprintf("timed out after %s", t.Timeout))
		}
		var ae *adapter.Error
		if errors.As(err, &ae) {
			return fail(ae.Code + ": " + ae.Message)
		}
		return fail(err.Error())
	}
	doc, err := s.strategyRun(id, workspace, t, req, res, ev, now)
	if err != nil {
		return fail("result rejected: " + err.Error())
	}
	return true, s.inTx(ctx, func(tx pgx.Tx) error {
		tag, err := tx.Exec(ctx, `UPDATE analytics.research_jobs SET status='succeeded', doc=$1, finished_at=now(), runtime_ms=$2
			WHERE run_id=$3 AND status='running' AND NOT cancel_requested`, doc, time.Since(started).Milliseconds(), id)
		if err != nil {
			return err
		}
		if tag.RowsAffected() == 0 {
			_, err = tx.Exec(ctx, "UPDATE analytics.research_jobs SET status='cancelled', finished_at=now() WHERE run_id=$1 AND status='running'", id)
			return err
		}
		art, ok := res["artifact"].(map[string]any)
		if inner, isMap := res["result"].(map[string]any); !ok && isMap {
			art, ok = inner["artifact"].(map[string]any)
		}
		if ok {
			raw, _ := json.Marshal(art)
			if err := contracts.ValidateAs(contracts.ResearchArtifact, raw); err != nil {
				return fmt.Errorf("research artifact rejected: %w", err)
			}
			h, _ := canon.Hash(raw)
			if _, err := tx.Exec(ctx, `INSERT INTO analytics.artifact_manifests (artifact_id, workspace_id, kind, subject, doc, output_hash) VALUES ($1,$2,$3,$4,$5,$6)
				ON CONFLICT (artifact_id) DO NOTHING`, fmt.Sprint(art["artifact_id"]), workspace, fmt.Sprint(art["kind"]), fmt.Sprint(art["subject"]), raw, h); err != nil {
				return err
			}
		}
		if err := s.emit(ctx, tx, workspace, "research.job", id, now, t.Component, map[string]any{"run_id": id, "template_id": t.ID, "status": "succeeded", "research_only": true}); err != nil {
			return err
		}
		return s.audit(ctx, tx, workspace, id, user, "research.run", "ok", now, map[string]any{"run_id": id, "template_id": t.ID, "output_hash": ev.OutputHash})
	})
}

// scopedParams assembles workspace data for templates that analyse the workspace's own portfolios.
func (s *Service) scopedParams(ctx context.Context, t Template, workspace string, now time.Time) (map[string]any, error) {
	rows, err := s.DB.Query(ctx, `SELECT DISTINCT ON (account_ref) doc FROM analytics.portfolio_snapshots WHERE workspace_id=$1 ORDER BY account_ref, as_of DESC`, workspace)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	docs := []any{}
	for rows.Next() {
		var raw []byte
		if err := rows.Scan(&raw); err != nil {
			return nil, err
		}
		d, err := toMap(json.RawMessage(raw))
		if err != nil {
			return nil, err
		}
		// A revoked or expired grant removes the account from analysis even if an older snapshot exists.
		if _, why, err := s.activeGrant(ctx, s.DB, fmt.Sprint(d["account_ref"]), workspace, "holdings.read", now); err != nil {
			return nil, err
		} else if why != "" {
			continue
		}
		docs = append(docs, d)
	}
	if len(docs) == 0 {
		return nil, errors.New("no readable portfolio snapshots; refresh portfolios first")
	}
	prices := []any{}
	prow, err := s.DB.Query(ctx, `SELECT DISTINCT ON (listing_id) listing_id, last_paise, received_at FROM reference.quotes WHERE last_paise IS NOT NULL ORDER BY listing_id, received_at DESC`)
	if err != nil {
		return nil, err
	}
	defer prow.Close()
	for prow.Next() {
		var l string
		var last int64
		var at time.Time
		if err := prow.Scan(&l, &last, &at); err != nil {
			return nil, err
		}
		prices = append(prices, map[string]any{"listing_id": l, "last_paise": last, "as_of": utc(at)})
	}
	return map[string]any{"as_of": utc(now), "portfolios": docs, "prices": prices}, nil
}

// strategyRun wraps an adapter job result as StrategyRun/v1.
func (s *Service) strategyRun(id, workspace string, t Template, params, res map[string]any, ev adapter.Evidence, now time.Time) (map[string]any, error) {
	// The replay engine is not a research engine and declares nothing; replaying a recorded stream is a read by
	// construction (the adapter op has no write path), so its result is labelled here.
	if t.ID == "market.replay" {
		res["research_only"] = true
		res["limitations"] = []any{"Replay of the recorded synthetic scenario stream on a virtual clock. Injected faults exist only inside this run; they do not touch the live read model or any order."}
	}
	if ro, _ := res["research_only"].(bool); !ro {
		// Artifact-style adapters (briefs) return {artifact}; job-style adapters must declare research_only.
		if _, isArtifact := res["artifact"]; !isArtifact {
			return nil, errors.New("adapter result does not declare research_only")
		}
	}
	limitations := []string{"Synthetic fixture data. Research only: not investment advice, not evidence of profitability, and never an order trigger."}
	if ls, ok := res["limitations"].([]any); ok {
		for _, l := range ls {
			limitations = append(limitations, fmt.Sprint(l))
		}
	}
	result, _ := res["result"].(map[string]any)
	if result == nil {
		result = map[string]any{}
		keys := make([]string, 0, len(res))
		for k := range res {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		for _, k := range keys {
			if k != "manifest" && k != "limitations" && k != "research_only" {
				result[k] = res[k]
			}
		}
	}
	resultHash, err := canon.HashValue(result)
	if err != nil {
		return nil, err
	}
	m, _ := res["manifest"].(map[string]any)
	str := func(k string) any {
		if v, ok := m[k].(string); ok && v != "" {
			return v
		}
		return nil
	}
	dataHash, _ := m["data_manifest_hash"].(string)
	if dataHash == "" {
		dataHash = ev.InputHash
	}
	if stated, ok := m["result_hash"].(string); ok && stated != resultHash {
		return nil, fmt.Errorf("adapter-stated result_hash %s does not match the result (%s)", stated, resultHash)
	}
	splits, _ := m["temporal_splits"].([]any)
	if splits == nil {
		splits = []any{}
	}
	var seed any
	if n, ok := m["seed"].(json.Number); ok {
		seed = n
	}
	doc := map[string]any{"schema_version": contracts.StrategyRun, "run_id": id, "mode": string(s.Mode), "workspace_id": workspace,
		"template_id": t.ID, "parameters": params, "status": "succeeded", "submitted_at": utc(now), "finished_at": utc(now), "error": nil,
		"manifest": map[string]any{"component": t.Component, "component_revision": ev.ComponentRevision, "data_manifest_hash": dataHash, "seed": seed,
			"fee_schedule_revision": str("fee_schedule_revision"), "calendar_revision": str("calendar_revision"), "temporal_splits": splits,
			"result_hash": resultHash, "native_schema": str("native_schema")},
		"result": result, "limitations": limitations, "research_only": true}
	if t.Scoped {
		doc["parameters"] = map[string]any{"scope": "workspace portfolios assembled by the coordinator"}
	}
	return doc, contracts.ValidateValue(contracts.StrategyRun, doc)
}
