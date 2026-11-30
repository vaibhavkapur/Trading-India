// Quant research, options lab, operations and connections.
import { useEffect, useState } from "react";
import { api, newKey } from "./api";
import type { Ctx } from "./views-trade";
import { ErrorBanner, inr, ist, Json, NA, Panel, Pill, short, Table, useAction, useLoad } from "./ui";

// Example parameters per template. They are starting points the user can edit; the server validates against its allowlist.
const PRESETS: Record<string, object> = {
  "research.company_brief": { symbol: "FIXCO", as_of: "2026-11-27T03:45:00Z" },
  "research.market_brief": { as_of: "2026-11-27T03:45:00Z" },
  "portfolio.intelligence": {},
  "broker.benchmark": { scenario: "baseline" },
  "equity.backtest": { strategy_id: "momentum_rotation", symbols: ["FIXCO", "DEMOBANK", "DEMOSTEEL", "SYN001", "SYN002", "SYN003"], start: "2025-01-01", end: "2026-11-26", initial_cash_paise: 100000000 },
  "pairs.walk_forward": { symbols: ["SYN002", "SYN010", "SYN018", "SYN026", "SYN034", "SYN042", "SYN050", "FIXCO"], borrow_policy: "strict_block", seed: 7 },
  "factor.portfolio": { signal_date: "2026-09-30" },
  "regime.detect": {},
  "venue.discrepancy": { symbol: "FIXCO", from: "2026-11-27T03:45:00Z", to: "2026-11-27T03:46:30Z" },
  "microstructure.features": { listing_id: "fixture:NSE:CASH:EQ:FIXCO", source_broker: "zerodha", from: "2026-11-27T03:45:00Z", to: "2026-11-27T03:46:30Z" },
  "market.replay": { axis: "receive_ts", pause_after: 40, faults: [{ kind: "drop", ordinal: 12 }, { kind: "delay", ordinal: 20, delay_ms: 250 }] },
  "options.chain": { expiry: "2026-12-15" },
  "options.strategy": { legs: [{ contract_id: "NIFTY-20261215-25000-CE", signed_lots: 1 }, { contract_id: "NIFTY-20261215-25200-CE", signed_lots: -1 }] },
  "options.margin": { legs: [{ contract_id: "NIFTY-20261215-25000-CE", side: "SELL", quantity_units: 50 }] },
  "options.backtest": { intents: [{ legs: [{ contract_id: "NIFTY-20261125-25000-CE", side: "buy", lots: 2 }] }], policy: "partial", exit: "expiry" },
  "options.vol_surface": { model: "pchip", expiries: ["2026-12-15"] },
};

function headline(result: any): [string, string][] {
  // Scalar top-level values (and one level down) give a quick read; everything else is in the tree below.
  const out: [string, string][] = [];
  const visit = (prefix: string, v: any, depth: number) => {
    if (out.length >= 14 || v === null || v === undefined) return;
    if (typeof v !== "object") { out.push([prefix, /_paise$/.test(prefix) && typeof v === "number" ? inr(v) : String(v)]); return; }
    if (Array.isArray(v)) { out.push([prefix, `${v.length} rows`]); return; }
    if (depth < 2) for (const [k, x] of Object.entries(v)) visit(prefix ? prefix + "." + k : k, x, depth + 1);
  };
  visit("", result, 0);
  return out;
}

function Jobs({ groups, title, note }: { groups: string[]; title: string; note: string }) {
  const tpl = useLoad(() => api.get("/research/templates"), []);
  const [tick, setTick] = useState(0);
  const runs = useLoad(() => api.get("/research/runs"), [tick]);
  const [template, setTemplate] = useState("");
  const [params, setParams] = useState("{}");
  const [sel, setSel] = useState("");
  const run = useLoad(() => (sel ? api.get("/research/runs/" + sel) : Promise.resolve(null)), [sel, tick]);
  const act = useAction();
  const templates = (tpl.data?.templates || []).filter((t: any) => groups.includes(t.group));
  useEffect(() => { if (!template && templates[0]) pick(templates[0].template_id); /* eslint-disable-next-line */ }, [tpl.data]);
  useEffect(() => {
    const busy = (runs.data?.runs || []).some((r: any) => r.status === "queued" || r.status === "running");
    if (!busy) return;
    const t = setTimeout(() => setTick((x) => x + 1), 1500);
    return () => clearTimeout(t);
  }, [runs.data]);
  const pick = (id: string) => { setTemplate(id); setParams(JSON.stringify(PRESETS[id] || {}, null, 1)); };
  const submit = () => act.run(async () => {
    let parsed: unknown;
    try { parsed = JSON.parse(params); } catch { throw Object.assign(new Error("Parameters are not valid JSON."), { code: "INVALID_INPUT" }); }
    const r = await api.post("/research/runs", { template_id: template, parameters: parsed });
    setSel(r.run_id); setTick((x) => x + 1);
  });
  const mine = (runs.data?.runs || []).filter((r: any) => groups.includes(r.group));
  const t = templates.find((x: any) => x.template_id === template);
  const doc = run.data?.run;
  return (
    <>
      <ErrorBanner error={act.error || runs.error} />
      <div className="layout-grid">
        <Panel title={title} id={"job-" + groups[0]}>
          <p className="muted">{note}</p>
          <div className="form-grid">
            <label htmlFor={"tpl-" + groups[0]}>Template (allowlisted)
              <select id={"tpl-" + groups[0]} value={template} onChange={(e) => pick(e.target.value)}>
                {templates.map((x: any) => <option key={x.template_id} value={x.template_id}>{x.title}</option>)}
              </select></label>
            <label htmlFor={"par-" + groups[0]}>Parameters (JSON; accepted: {(t?.parameters || []).join(", ") || "none"})
              <textarea id={"par-" + groups[0]} rows={7} value={params} onChange={(e) => setParams(e.target.value)} spellCheck={false} /></label>
            <div className="form-actions"><button className="primary" disabled={act.pending || !template} onClick={submit}>Queue job</button>
              <span className="muted">{t ? `${t.component} · limit ${t.timeout_seconds}s` : ""}</span></div>
          </div>
        </Panel>
        <Panel title="Jobs" id={"runs-" + groups[0]} actions={<button onClick={() => setTick((x) => x + 1)}>Refresh</button>}>
          <Table head={["Run", "Template", "Status", "Runtime"]} empty="No jobs yet."
            rows={mine.map((r: any) => [<button onClick={() => setSel(r.run_id)}>{short(r.run_id, 14)}</button>, r.template_id, <Pill value={r.status} />,
              r.runtime_ms === null ? NA : `${(r.runtime_ms / 1000).toFixed(1)} s`])} />
        </Panel>
      </div>
      {run.data && <Panel title={`${run.data.title} — ${run.data.status}`} id={"res-" + groups[0]}
        actions={["queued", "running"].includes(run.data.status) ? <button className="danger" onClick={() => act.run(async () => { await api.post(`/research/runs/${sel}/cancel`); setTick((x) => x + 1); })}>Cancel</button> : undefined}>
        {run.data.status === "failed" && <div className="banner error" role="alert">Failed: {run.data.error}. No result was produced.</div>}
        {run.data.status === "cancelled" && <div className="banner warn">Cancelled. No result was produced.</div>}
        {doc && <>
          <div className="banner warn" role="note">Research only. Synthetic data; not evidence of profitability and never an order trigger.</div>
          <Table head={["Result", "Value"]} empty="No scalar results." rows={headline(doc.result).map(([k, v]) => [k, v])} />
          <h3>Manifest</h3>
          <p className="muted">Component {doc.manifest.component} @ {short(doc.manifest.component_revision, 12)} · data {short(doc.manifest.data_manifest_hash, 22)} · result {short(doc.manifest.result_hash, 22)} · seed {doc.manifest.seed ?? NA}</p>
          <h3>Assumptions and limitations</h3>
          <ul>{doc.limitations.map((l: string, i: number) => <li key={i} className="muted">{l}</li>)}</ul>
          <h3>Full result</h3><Json value={doc.result} />
        </>}
      </Panel>}
    </>
  );
}

export const QuantResearch = (_: Ctx) => <Jobs groups={["Quant", "Microstructure", "Research", "Portfolio"]} title="Research job"
  note="Bounded, allowlisted jobs over the shared synthetic history. Point-in-time inputs, walk-forward evaluation, costs and borrow constraints are applied by the underlying engines." />;
export const OptionsLab = (_: Ctx) => <Jobs groups={["Options"]} title="Options lab (research only)"
  note="Hypothetical legs on a synthetic NIFTY chain: payoff, model Greeks, margin estimates, surface diagnostics and multi-leg simulation. Model output is labelled as such. No option order can be created anywhere in this application." />;

export function Operations({ status, reloadStatus, tick }: Ctx) {
  const cases = useLoad(() => api.get("/reconciliation/cases"), [tick]);
  const act = useAction();
  const [recon, setRecon] = useState<any>(null);
  const [reason, setReason] = useState("");
  const [corr, setCorr] = useState("");
  const [trace, setTrace] = useState<any>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const ks = status.kill_switch;
  return (
    <>
      <ErrorBanner error={act.error || cases.error} />
      <div className="layout-grid">
        <Panel title="Kill switch" id="op-ks">
          <p>{ks.active ? <Pill value="DENIED" label="ACTIVE" /> : <Pill value="pass" label="off" />} {ks.reason || ""} {ks.changed_at ? `(changed ${ist(ks.changed_at)})` : ""}</p>
          <p className="muted">When active: no new proposals, approvals, submissions or dispatch. Working orders are not cancelled and are never marked cancelled by the switch.</p>
          <div className="form-grid">
            <label htmlFor="ks-reason">Reason (required, recorded in the audit trail)
              <input id="ks-reason" value={reason} onChange={(e) => setReason(e.target.value)} /></label>
            <div className="form-actions">
              <button className={ks.active ? "primary" : "danger"} disabled={act.pending || !reason.trim()}
                onClick={() => act.run(async () => { await api.post("/controls/kill-switch", { active: !ks.active, reason }, newKey()); setReason(""); reloadStatus(); })}>
                {ks.active ? "Clear kill switch" : "Activate kill switch"}</button>
            </div>
          </div>
        </Panel>
        <Panel title="Post-trade reconciliation" id="op-recon">
          <p className="muted">Matches simulated fills against a synthetic contract note. The second button changes one charge on the synthetic note by 3 paise to exercise the exception path; the case says so.</p>
          <div className="form-actions">
            <button disabled={act.pending} onClick={() => act.run(async () => { setRecon(await api.post("/reconciliation/runs", {})); cases.reload(); })}>Reconcile</button>
            <button disabled={act.pending} onClick={() => act.run(async () => { setRecon(await api.post("/reconciliation/runs", { perturb_charge_paise: 3 })); cases.reload(); })}>Reconcile against a perturbed note</button>
          </div>
          {recon && <p>{recon.trades} trades · {recon.matched} matched · {recon.cases.length} breaks ({recon.new_cases} new){recon.perturbation.length ? " · " + recon.perturbation.join("; ") : ""}</p>}
        </Panel>
      </div>
      <Panel title="Exceptions" id="op-cases">
        <Table head={["Case", "Category", "Severity", "Status", "Evidence", "Review"]} empty="No reconciliation cases."
          rows={(cases.data?.cases || []).map((c: any) => [short(c.case_id, 16), c.category, <Pill value={c.severity} />, <Pill value={c.status} />, <Json value={c.evidence} />,
            <span>
              {c.review_history.map((r: any, i: number) => <div key={i} className="muted">{r.reviewer_id}: {r.disposition} — {r.note}</div>)}
              <input aria-label={"Review note for " + c.case_id} placeholder="Review note" value={notes[c.case_id] || ""} onChange={(e) => setNotes({ ...notes, [c.case_id]: e.target.value })} />
              <button disabled={act.pending || !(notes[c.case_id] || "").trim()} onClick={() => act.run(async () => { await api.post(`/reconciliation/cases/${c.case_id}/review`, { note: notes[c.case_id], disposition: "acknowledged" }); cases.reload(); })}>Add review</button>
            </span>])} />
        <p className="muted">Cases are never corrected destructively; a review appends evidence.</p>
      </Panel>
      <Panel title="Audit trace" id="op-audit">
        <div className="form-grid">
          <label htmlFor="au-corr">Correlation id (shown on a proposal)
            <input id="au-corr" value={corr} onChange={(e) => setCorr(e.target.value.trim())} /></label>
          <div className="form-actions"><button disabled={act.pending || !corr} onClick={() => act.run(async () => setTrace(await api.get("/audit/" + encodeURIComponent(corr))))}>Load trace</button></div>
        </div>
        {trace && <>
          <p>Hash chain {trace.chain_verified ? <Pill value="pass" label="verified" /> : <Pill value="DENIED" label="broken" />} <span className="muted">{trace.note}</span></p>
          <ul className="checks-list">{trace.events.map((e: any) => <li key={e.seq} className={e.outcome === "ok" ? "ok" : "fail"}>{ist(e.occurred_at)} · {e.actor} · {e.action} · {e.outcome} <Json value={e.detail} /></li>)}</ul>
        </>}
      </Panel>
    </>
  );
}

export function Connections({ tick }: Ctx) {
  const conns = useLoad(() => api.get("/connections"), [tick]);
  const act = useAction();
  const [confirm, setConfirm] = useState("");
  return (
    <Panel title="Connections and consent" id="cn">
      <ErrorBanner error={act.error || conns.error} />
      <Table head={["Account", "Broker", "Mode", "Grant", "Capabilities", "Expires", "Live execution", ""]} empty="No accounts."
        rows={(conns.data?.connections || []).map((c: any) => [c.alias, c.broker, <Pill value={c.mode === "fixture" ? "queued" : "warning"} label={c.mode} />, <Pill value={c.status} />,
          (c.capabilities || []).join(", ") || NA, ist(c.expires_at), "Prohibited",
          c.status === "active" ? (confirm === c.account_ref
            ? <span><button className="danger" disabled={act.pending} onClick={() => act.run(async () => { await api.post(`/connections/${c.account_ref}/revoke`, { reason: "revoked by owner in the workstation" }); setConfirm(""); conns.reload(); })}>Confirm revoke</button>
              <button onClick={() => setConfirm("")}>Keep</button></span>
            : <button onClick={() => setConfirm(c.account_ref)}>Revoke consent</button>) : ""])} />
      <p className="muted">Accounts are shown by masked alias only. Tokens never reach this application's UI, the agent, or its logs. Revocation takes effect immediately for reads, previews, approvals and dispatch.</p>
    </Panel>
  );
}
