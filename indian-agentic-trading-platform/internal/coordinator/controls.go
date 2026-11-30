package coordinator

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"

	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/contracts"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/adapter"
	"github.com/vaibhavkapur/Trading-India/indian-agentic-trading-platform/internal/canon"
)

// SetKillSwitch changes the persistent kill switch. Activating it blocks new
// proposals, approvals, submissions and dispatch of queued orders. It does not
// cancel working orders and never marks one cancelled. Deactivating it returns
// blocked dispatch jobs to the queue, where their own deadlines still apply.
func (s *Service) SetKillSwitch(ctx context.Context, p Principal, active bool, reason, idemKey string) (json.RawMessage, int, error) {
	payload := map[string]any{"active": active, "reason": reason, "actor": p.UserID}
	return s.idempotent(ctx, p.WorkspaceID, "kill-switch", idemKey, payload, func() (any, error) {
		if !p.Has("operator") {
			return nil, apiErr(403, "FORBIDDEN", "only an operator can change the kill switch")
		}
		if strings.TrimSpace(reason) == "" {
			return nil, apiErr(400, "INVALID_INPUT", "a reason is required")
		}
		now, err := s.Now(ctx)
		if err != nil {
			return nil, err
		}
		// The flagship's own durable flag is authoritative for the execution path and is written first when
		// activating, so a compliance-engine outage can never delay a stop. The engine's switch is kept in step.
		write := func() error {
			return s.inTx(ctx, func(tx pgx.Tx) error {
				if _, err := tx.Exec(ctx, "UPDATE operations.platform SET kill_switch=$1, kill_reason=$2, kill_actor=$3, kill_changed_at=$4", active, reason, p.UserID, now); err != nil {
					return err
				}
				if !active {
					if _, err := tx.Exec(ctx, "UPDATE workflow.outbox SET state='pending', updated_at=now() WHERE state='blocked'"); err != nil {
						return err
					}
				}
				if err := s.emit(ctx, tx, p.WorkspaceID, "killswitch.changed", newID("corr"), now, "coordinator", map[string]any{"active": active, "reason": reason}); err != nil {
					return err
				}
				return s.audit(ctx, tx, p.WorkspaceID, "kill-switch", p.UserID, "killswitch.set", "ok", now, map[string]any{"active": active, "reason": reason})
			})
		}
		var native map[string]any
		engine := func() error {
			_, err := s.Ad.Call(ctx, cCompliance, "kill_switch", map[string]any{"active": active, "reason": reason, "actor": p.UserID}, &native)
			return err
		}
		var engineErr error
		if active {
			if err := write(); err != nil {
				return nil, err
			}
			engineErr = engine()
		} else {
			// Clearing requires the compliance engine to agree first; otherwise the flagship stays stopped.
			if err := engine(); err != nil {
				return nil, apiErr(503, "COMPLIANCE_ENGINE_UNAVAILABLE", "kill switch stays active: %v", err)
			}
			if err := write(); err != nil {
				return nil, err
			}
		}
		out := map[string]any{"active": active, "reason": reason, "changed_at": utc(now), "compliance_engine": native}
		if engineErr != nil {
			out["compliance_engine_error"] = engineErr.Error()
		}
		return out, nil
	})
}

// RevokeGrant revokes the live grant on an account immediately. Every later
// read, preview, approval, submit and dispatch re-checks the grant, so an
// approved but not yet dispatched order is blocked.
func (s *Service) RevokeGrant(ctx context.Context, p Principal, accountRef, reason string) (map[string]any, error) {
	if !p.Has("owner") {
		return nil, apiErr(403, "FORBIDDEN", "only the owner can revoke consent")
	}
	acct, err := s.account(ctx, s.DB, accountRef, p.WorkspaceID)
	if err != nil {
		return nil, err
	}
	now, err := s.Now(ctx)
	if err != nil {
		return nil, err
	}
	var n int64
	err = s.inTx(ctx, func(tx pgx.Tx) error {
		tag, err := tx.Exec(ctx, `UPDATE identity.grants SET revoked_at=$1, revoke_reason=$2, grant_version=grant_version+1
			WHERE account_ref=$3 AND workspace_id=$4 AND revoked_at IS NULL`, now, reason, accountRef, p.WorkspaceID)
		if err != nil {
			return err
		}
		n = tag.RowsAffected()
		if err := s.emit(ctx, tx, p.WorkspaceID, "grant.revoked", newID("corr"), now, "coordinator", map[string]any{"account_ref": accountRef, "reason": reason}); err != nil {
			return err
		}
		return s.audit(ctx, tx, p.WorkspaceID, "grant", p.UserID, "grant.revoke", "ok", now, map[string]any{"account_alias": acct.Alias, "reason": reason})
	})
	if err != nil {
		return nil, err
	}
	out := map[string]any{"account_ref": accountRef, "grants_revoked": n, "revoked_at": utc(now)}
	// The flagship's revocation is already effective. The auth gateway's handle is revoked as well; if that fails it is reported, not hidden.
	var native map[string]any
	if _, err := s.Ad.Call(ctx, cAuth, "revoke", map[string]any{"account_ref": accountRef, "workspace_id": p.WorkspaceID, "reason": reason}, &native); err != nil {
		out["auth_gateway_error"] = err.Error()
	} else {
		out["auth_gateway"] = native
	}
	return out, nil
}

// Connections lists the workspace's accounts with their grant status. Aliases only.
func (s *Service) Connections(ctx context.Context, p Principal) ([]map[string]any, error) {
	now, err := s.Now(ctx)
	if err != nil {
		return nil, err
	}
	rows, err := s.DB.Query(ctx, `SELECT a.account_ref, a.broker, a.alias, a.paper_execution, g.grant_id, g.grant_version, g.capabilities, g.expires_at, g.revoked_at
		FROM identity.accounts a LEFT JOIN identity.grants g ON g.account_ref=a.account_ref AND g.workspace_id=a.workspace_id
		WHERE a.workspace_id=$1 ORDER BY a.account_ref`, p.WorkspaceID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := []map[string]any{}
	for rows.Next() {
		var ref, broker, alias string
		var paper bool
		var gid *string
		var ver *int
		var caps []string
		var exp, rev *time.Time
		if err := rows.Scan(&ref, &broker, &alias, &paper, &gid, &ver, &caps, &exp, &rev); err != nil {
			return nil, err
		}
		status := "none"
		switch {
		case gid == nil:
		case rev != nil && !rev.After(now):
			status = "revoked"
		case exp != nil && !now.Before(*exp):
			status = "expired"
		default:
			status = "active"
		}
		out = append(out, map[string]any{"account_ref": ref, "broker": broker, "alias": alias, "mode": string(s.Mode), "paper_execution": paper,
			"grant_id": gid, "grant_version": ver, "capabilities": caps, "expires_at": exp, "revoked_at": rev, "status": status,
			"live_execution": "prohibited"})
	}
	return out, rows.Err()
}

// RefreshPortfolios reads each granted account through the read-only MCP
// gateway (after the auth gateway confirms access) and stores the snapshot in
// the broker-read namespace. These snapshots never feed the paper ledger.
func (s *Service) RefreshPortfolios(ctx context.Context, p Principal) ([]map[string]any, error) {
	now, err := s.Now(ctx)
	if err != nil {
		return nil, err
	}
	conns, err := s.Connections(ctx, p)
	if err != nil {
		return nil, err
	}
	out := []map[string]any{}
	for _, c := range conns {
		ref := c["account_ref"].(string)
		entry := map[string]any{"account_ref": ref, "alias": c["alias"], "broker": c["broker"]}
		out = append(out, entry)
		if _, why, err := s.activeGrant(ctx, s.DB, ref, p.WorkspaceID, "holdings.read", now); err != nil {
			return nil, err
		} else if why != "" {
			entry["status"], entry["reason"] = "denied", why
			continue
		}
		var access struct {
			Allowed bool    `json:"allowed"`
			Code    *string `json:"code"`
		}
		if _, err := s.Ad.Call(ctx, cAuth, "check_access", map[string]any{"account_ref": ref, "capability": "holdings.read", "workspace_id": p.WorkspaceID}, &access); err != nil {
			entry["status"], entry["reason"] = "unavailable", err.Error()
			continue
		}
		if !access.Allowed {
			entry["status"], entry["reason"] = "denied", fmt.Sprintf("auth gateway: %v", deref(access.Code))
			continue
		}
		var res struct {
			Snapshot json.RawMessage `json:"snapshot"`
		}
		if _, err := s.Ad.Call(ctx, cMCP, "portfolio", map[string]any{"account_ref": ref, "workspace_id": p.WorkspaceID}, &res); err != nil {
			entry["status"], entry["reason"] = "unavailable", err.Error()
			continue
		}
		if err := contracts.ValidateAs(contracts.PortfolioSnapshot, res.Snapshot); err != nil {
			entry["status"], entry["reason"] = "rejected", err.Error()
			continue
		}
		var head struct {
			SnapshotID  string `json:"snapshot_id"`
			Mode        string `json:"mode"`
			WorkspaceID string `json:"workspace_id"`
			AccountRef  string `json:"account_ref"`
		}
		_ = json.Unmarshal(res.Snapshot, &head)
		if s.Mode.Check(head.Mode) != nil || head.WorkspaceID != p.WorkspaceID || head.AccountRef != ref {
			entry["status"], entry["reason"] = "rejected", "snapshot scope does not match the request"
			continue
		}
		h, _ := canon.Hash(res.Snapshot)
		if _, err := s.DB.Exec(ctx, `INSERT INTO analytics.portfolio_snapshots (snapshot_id, workspace_id, account_ref, doc, as_of) VALUES ($1,$2,$3,$4,$5)
			ON CONFLICT (snapshot_id) DO UPDATE SET doc=EXCLUDED.doc, as_of=EXCLUDED.as_of`, "pfs_"+h[7:27]+"_"+ref[5:], p.WorkspaceID, ref, []byte(res.Snapshot), now); err != nil {
			return nil, err
		}
		entry["status"] = "ok"
	}
	return out, nil
}

// RefreshMissingPortfolios takes the first broker-read snapshot for every workspace that has none yet, acting as each
// workspace's own owner. Without snapshots the consolidated risk view is incomplete and every proposal is judged on a
// partial book. Later refreshes are an explicit user action.
func (s *Service) RefreshMissingPortfolios(ctx context.Context) error {
	rows, err := s.DB.Query(ctx, `SELECT u.user_id, u.workspace_id, u.roles FROM identity.users u
		WHERE 'owner' = ANY(u.roles) AND NOT EXISTS (SELECT 1 FROM analytics.portfolio_snapshots p WHERE p.workspace_id = u.workspace_id)
		ORDER BY u.workspace_id, u.user_id`)
	if err != nil {
		return err
	}
	var owners []Principal
	for rows.Next() {
		var p Principal
		if err := rows.Scan(&p.UserID, &p.WorkspaceID, &p.Roles); err != nil {
			rows.Close()
			return err
		}
		owners = append(owners, p)
	}
	rows.Close()
	seen := map[string]bool{}
	for _, p := range owners {
		if seen[p.WorkspaceID] {
			continue
		}
		seen[p.WorkspaceID] = true
		if _, err := s.RefreshPortfolios(ctx, p); err != nil {
			return err
		}
	}
	return nil
}

func deref(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// Portfolio returns one account's view: the broker-read snapshot and, for
// paper accounts, the paper book — two namespaces that are never merged.
func (s *Service) Portfolio(ctx context.Context, p Principal, accountRef string) (map[string]any, error) {
	acct, err := s.account(ctx, s.DB, accountRef, p.WorkspaceID)
	if err != nil {
		return nil, err
	}
	now, err := s.Now(ctx)
	if err != nil {
		return nil, err
	}
	if _, why, err := s.activeGrant(ctx, s.DB, accountRef, p.WorkspaceID, "holdings.read", now); err != nil {
		return nil, err
	} else if why != "" {
		return nil, apiErr(403, "GRANT_INVALID", "%s", why)
	}
	out := map[string]any{"account_ref": acct.Ref, "alias": acct.Alias, "broker": acct.Broker, "mode": string(s.Mode), "as_of": utc(now),
		"broker_read": nil, "paper": nil}
	var raw []byte
	err = s.DB.QueryRow(ctx, "SELECT doc FROM analytics.portfolio_snapshots WHERE account_ref=$1 ORDER BY as_of DESC LIMIT 1", accountRef).Scan(&raw)
	if err == nil {
		out["broker_read"] = json.RawMessage(raw)
	} else if !errors.Is(err, pgx.ErrNoRows) {
		return nil, err
	}
	if acct.PaperExecution {
		doc, err := s.paperSnapshot(ctx, p.WorkspaceID, acct.Ref, acct.Broker, now)
		if err != nil {
			return nil, err
		}
		out["paper"] = doc
	}
	return out, nil
}

// ConsolidatedRisk runs the cross-broker risk engine over the workspace with no hypothetical order.
func (s *Service) ConsolidatedRisk(ctx context.Context, p Principal) (map[string]any, error) {
	now, err := s.Now(ctx)
	if err != nil {
		return nil, err
	}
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
	var res map[string]any
	ev, err := s.Ad.Call(ctx, cRisk, "assess", map[string]any{"as_of": utc(now), "portfolios": docs, "prices": prices, "sectors": sectors}, &res)
	if err != nil {
		if adapter.IsUncertain(err) {
			return nil, apiErr(503, "RISK_ENGINE_UNAVAILABLE", "%v", err)
		}
		return nil, apiErr(422, "RISK_ENGINE_REJECTED", "%v", err)
	}
	res["flagship_missing_coverage"] = missing
	res["evidence"] = evidenceRef(ev)
	return res, nil
}

// EventsAfter returns up to limit stream events after cursor for the workspace.
// oldest is the smallest cursor still retained for the workspace (0 if none):
// a client whose cursor is older must resnapshot.
func (s *Service) EventsAfter(ctx context.Context, workspace string, after int64, limit int) (events []map[string]any, oldest int64, err error) {
	if limit <= 0 || limit > 500 {
		limit = 500
	}
	_ = s.DB.QueryRow(ctx, "SELECT COALESCE(MIN(cursor),0) FROM operations.events WHERE workspace_id=$1", workspace).Scan(&oldest)
	rows, err := s.DB.Query(ctx, "SELECT cursor, doc FROM operations.events WHERE workspace_id=$1 AND cursor > $2 ORDER BY cursor LIMIT $3", workspace, after, limit)
	if err != nil {
		return nil, 0, err
	}
	defer rows.Close()
	for rows.Next() {
		var c int64
		var raw []byte
		if err := rows.Scan(&c, &raw); err != nil {
			return nil, 0, err
		}
		events = append(events, map[string]any{"cursor": c, "event": json.RawMessage(raw)})
	}
	return events, oldest, rows.Err()
}

// AuditTrace returns the workspace's audit events for one correlation id and
// verifies the workspace hash chain up to the last returned event.
func (s *Service) AuditTrace(ctx context.Context, p Principal, correlation string) (map[string]any, error) {
	rows, err := s.DB.Query(ctx, `SELECT seq, correlation_id, actor, action, outcome, detail, occurred_at, prev_hash, hash
		FROM operations.audit_events WHERE workspace_id=$1 ORDER BY seq`, p.WorkspaceID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	events := []map[string]any{}
	chainOK := true
	prev := "sha256:" + strings.Repeat("0", 64)
	for rows.Next() {
		var seq int64
		var corr, actor, action, outcome, prevHash, hash string
		var detail []byte
		var at time.Time
		if err := rows.Scan(&seq, &corr, &actor, &action, &outcome, &detail, &at, &prevHash, &hash); err != nil {
			return nil, err
		}
		d, err := toMap(json.RawMessage(detail))
		if err != nil {
			return nil, err
		}
		want, err := canon.HashValue(map[string]any{"prev_hash": prevHash, "workspace_id": p.WorkspaceID, "correlation_id": corr, "actor": actor,
			"action": action, "outcome": outcome, "occurred_at": utc(at), "detail": d})
		if err != nil || want != hash || prevHash != prev {
			chainOK = false
		}
		prev = hash
		if corr == correlation {
			events = append(events, map[string]any{"seq": seq, "actor": actor, "action": action, "outcome": outcome, "detail": json.RawMessage(detail),
				"occurred_at": utc(at), "hash": hash})
		}
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	if len(events) == 0 {
		return nil, errNotFound
	}
	return map[string]any{"correlation_id": correlation, "events": events, "chain_verified": chainOK,
		"note": "The hash chain is tamper-evident, not tamper-proof."}, nil
}

// Cases lists reconciliation cases for the workspace.
func (s *Service) Cases(ctx context.Context, p Principal) ([]json.RawMessage, error) {
	return jsonRows(ctx, s.DB, "SELECT doc FROM operations.reconciliation_cases WHERE workspace_id=$1 ORDER BY opened_at DESC, case_id", p.WorkspaceID)
}

// ReviewCase appends review evidence to a case. Nothing in the case is edited or removed.
func (s *Service) ReviewCase(ctx context.Context, p Principal, caseID, note, disposition string) (json.RawMessage, error) {
	if !p.Has("operator") && !p.Has("owner") {
		return nil, apiErr(403, "FORBIDDEN", "only an owner or operator can review a case")
	}
	if strings.TrimSpace(note) == "" || strings.TrimSpace(disposition) == "" {
		return nil, apiErr(400, "INVALID_INPUT", "note and disposition are required")
	}
	now, err := s.Now(ctx)
	if err != nil {
		return nil, err
	}
	var out []byte
	err = s.inTx(ctx, func(tx pgx.Tx) error {
		var ws string
		var raw []byte
		err := tx.QueryRow(ctx, "SELECT workspace_id, doc FROM operations.reconciliation_cases WHERE case_id=$1 FOR UPDATE", caseID).Scan(&ws, &raw)
		if errors.Is(err, pgx.ErrNoRows) || (err == nil && ws != p.WorkspaceID) {
			return errNotFound
		}
		if err != nil {
			return err
		}
		doc, err := toMap(json.RawMessage(raw))
		if err != nil {
			return err
		}
		history, _ := doc["review_history"].([]any)
		doc["review_history"] = append(history, map[string]any{"reviewer_id": p.UserID, "reviewed_at": utc(now), "note": note, "disposition": disposition})
		doc["status"] = "reviewed"
		if err := contracts.ValidateValue(contracts.ReconciliationCase, doc); err != nil {
			return err
		}
		out, _ = json.Marshal(doc)
		if _, err := tx.Exec(ctx, "UPDATE operations.reconciliation_cases SET doc=$1, status='reviewed' WHERE case_id=$2", doc, caseID); err != nil {
			return err
		}
		return s.audit(ctx, tx, p.WorkspaceID, caseID, p.UserID, "reconciliation.review", "ok", now, map[string]any{"case_id": caseID, "disposition": disposition})
	})
	return out, err
}

// LedgerCheck verifies the projected ledger: every transaction balances and
// the grand totals balance. imbalance_paise must be zero.
func (s *Service) LedgerCheck(ctx context.Context) (map[string]any, error) {
	var txs, entries, debit, credit, bad int64
	if err := s.DB.QueryRow(ctx, `SELECT (SELECT count(*) FROM ledger.ledger_transactions), count(*), COALESCE(SUM(debit_paise),0), COALESCE(SUM(credit_paise),0)
		FROM ledger.ledger_entries`).Scan(&txs, &entries, &debit, &credit); err != nil {
		return nil, err
	}
	if err := s.DB.QueryRow(ctx, `SELECT count(*) FROM (SELECT transaction_id FROM ledger.ledger_entries GROUP BY transaction_id
		HAVING SUM(debit_paise) <> SUM(credit_paise)) x`).Scan(&bad); err != nil {
		return nil, err
	}
	return map[string]any{"transactions": txs, "entries": entries, "debit_paise": debit, "credit_paise": credit,
		"imbalance_paise": debit - credit, "unbalanced_transactions": bad}, nil
}
