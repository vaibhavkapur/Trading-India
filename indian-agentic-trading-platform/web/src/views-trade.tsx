// Overview, market watch, portfolio, agent workspace, approval ticket, orders and fills.
import { FormEvent, useEffect, useState } from "react";
import { api, newKey } from "./api";
import { ErrorBanner, inr, ist, Json, listingLabel, NA, Panel, Pill, qty, short, Stat, Table, useAction, useLoad } from "./ui";

export type Ctx = { status: any; reloadStatus: () => void; tick: number; go: (tab: string) => void; draft: any; setDraft: (d: any) => void };

export function Overview({ status, reloadStatus, tick }: Ctx) {
  const conns = useLoad(() => api.get("/connections"), [tick]);
  const act = useAction();
  const advance = (body: object) => act.run(async () => { await api.post("/fixture/advance", body); reloadStatus(); });
  const paper = useLoad(async () => {
    const c = await api.get("/connections");
    const out = [];
    for (const a of c.connections.filter((x: any) => x.paper_execution && x.status === "active")) out.push(await api.get("/portfolios/" + a.account_ref));
    return out;
  }, [tick]);
  const comp = status.components;
  return (
    <>
      <div className="stats-grid">
        <Stat label="Mode" value={status.mode.toUpperCase()} hint="Synthetic data. Live execution is not implemented." />
        <Stat label="Scenario clock" value={ist(status.virtual_now)} hint={`Market date ${status.market_date}`} />
        <Stat label="Kill switch" value={status.kill_switch.active ? "ACTIVE" : "Off"} hint={status.kill_switch.reason || "No new risk is blocked"} />
        <Stat label="Ledger imbalance" value={inr(status.ledger.imbalance_paise)} hint={`${status.ledger.transactions} balanced transactions`} />
        <Stat label="Unknown orders" value={qty(status.queues.unknown_orders)} hint={`${status.queues.open_reservations} open reservations`} />
        <Stat label="Components integrated" value={comp ? `${comp.integrated} / ${comp.total}` : NA} hint="Derived from recorded test evidence" />
      </div>
      <ErrorBanner error={act.error || conns.error || paper.error} />
      <div className="layout-grid">
        <Panel title="Virtual paper accounts" id="ov-paper">
          <Table head={["Account", "Free cash", "Reserved for open orders", "Positions"]} empty="No paper accounts with a live grant."
            rows={(paper.data || []).map((p: any) => [p.alias, inr(p.paper?.cash?.available_paise), inr(p.paper?.cash?.reserved_paise),
              (p.paper?.holdings || []).map((h: any) => `${listingLabel(h.listing_id)} × ${qty(h.quantity)}`).join(", ") || "None"])} />
          <p className="muted">Paper balances are virtual. They start from scenario cash and are never fed by broker holdings.</p>
        </Panel>
        <Panel title="Fixture clock" id="ov-clock">
          <p>The scenario clock moves only when you advance it. Quotes older than {status ? "5 s" : ""} are stale, and proposals expire after 120 s of scenario time.</p>
          <div className="form-actions">
            <button disabled={act.pending} onClick={() => advance({ events: 100 })}>Replay 100 market events</button>
            <button disabled={act.pending} onClick={() => advance({ seconds: 5 })}>Advance 5 s</button>
            <button disabled={act.pending} onClick={() => advance({ seconds: 60 })}>Advance 60 s</button>
          </div>
          <p className="muted">Stream cursor {status.market_cursor}. Policy {status.policy_revision}. Fees {status.fee_revision}.</p>
        </Panel>
      </div>
      <Panel title="Service health and integration" id="ov-health">
        <Table head={["#", "Component", "Phase", "Integration status"]} empty="Component lock not generated yet (make report)."
          rows={(comp?.items || []).map((c: any) => [c.number, c.name, c.phase, <Pill value={c.status} />])} />
      </Panel>
    </>
  );
}

export function MarketWatch({ tick }: Ctx) {
  const q = useLoad(() => api.get("/quotes"), [tick]);
  const rows: any[] = [];
  for (const s of q.data?.snapshots || []) for (const x of s.quotes) rows.push([listingLabel(s.listing_id), x.source.broker, inr(x.bid_paise), inr(x.ask_paise),
    inr(x.last_paise), x.bid_qty === null ? "No depth" : `${qty(x.bid_qty)} × ${qty(x.ask_qty)}`, x.age_ms === null ? NA : `${(x.age_ms / 1000).toFixed(1)} s`, <Pill value={x.quality} />]);
  return (
    <Panel title="Market watch" id="mw" actions={<button onClick={q.reload}>Refresh</button>}>
      <ErrorBanner error={q.error} />
      <p className="muted">Quotes as of {ist(q.data?.as_of)}. One row per broker source; a missing bid or ask is shown as unavailable, never as zero. Exchange sequence numbers are not provided by these feeds.</p>
      <Table head={["Listing", "Source", "Bid", "Ask", "Last", "Top-of-book size", "Age", "Quality"]} rows={rows} empty="No quotes yet. Advance the fixture clock on the Overview tab." />
    </Panel>
  );
}

export function Portfolio({ tick }: Ctx) {
  const conns = useLoad(() => api.get("/connections"), [tick]);
  const [sel, setSel] = useState("");
  const act = useAction();
  const [risk, setRisk] = useState<any>(null);
  const [refreshed, setRefreshed] = useState<any>(null);
  const active = (conns.data?.connections || []).filter((c: any) => c.status === "active");
  const account = sel || active[0]?.account_ref || "";
  const pf = useLoad(() => (account ? api.get("/portfolios/" + account) : Promise.resolve(null)), [account, tick, refreshed]);
  const b = pf.data?.broker_read;
  return (
    <>
      <ErrorBanner error={act.error || pf.error || conns.error} />
      <Panel title="Accounts" id="pf-acct" actions={<>
        <button disabled={act.pending} onClick={() => act.run(async () => setRefreshed(await api.post("/portfolios/refresh")))}>Refresh broker snapshots</button>
        <button disabled={act.pending} onClick={() => act.run(async () => setRisk(await api.get("/portfolios/consolidated")))}>Run consolidated risk</button></>}>
        <nav className="tabs" aria-label="Accounts">
          {active.map((c: any) => <button key={c.account_ref} className={c.account_ref === account ? "active" : ""} onClick={() => setSel(c.account_ref)}>{c.alias}</button>)}
        </nav>
        {refreshed && <p className="muted">Refresh: {refreshed.accounts.map((a: any) => `${a.alias}: ${a.status}${a.reason ? " (" + a.reason + ")" : ""}`).join("; ")}</p>}
      </Panel>
      <div className="layout-grid">
        <Panel title="Broker snapshot (read-only, via MCP gateway)" id="pf-broker">
          {!b && <p>No snapshot stored yet. Choose “Refresh broker snapshots”.</p>}
          {b && <>
            {!b.coverage.complete && <div className="banner warn" role="status">Incomplete coverage: {b.coverage.missing.join(", ")} unavailable. Totals below exclude what is missing.</div>}
            <p>Cash available {inr(b.cash.available_paise)} · as of {ist(b.as_of)}</p>
            <Table head={["Holding", "Quantity", "Free", "Pledged", "Average cost"]} empty="No holdings."
              rows={b.holdings.map((h: any) => [listingLabel(h.listing_id), qty(h.quantity), qty(h.free_quantity), qty(h.pledged_quantity),
                h.cost_basis_available ? inr(h.avg_cost_paise) : "Cost basis unavailable"])} />
          </>}
        </Panel>
        <Panel title="Paper book (virtual)" id="pf-paper">
          {!pf.data?.paper && <p>This account is read-only; it has no paper book.</p>}
          {pf.data?.paper && <>
            <p>Free cash {inr(pf.data.paper.cash.available_paise)} · reserved {inr(pf.data.paper.cash.reserved_paise)}</p>
            <Table head={["Position", "Quantity"]} empty="No paper positions." rows={pf.data.paper.holdings.map((h: any) => [listingLabel(h.listing_id), qty(h.quantity)])} />
            <p className="muted">Simulated. Not real account performance.</p>
          </>}
        </Panel>
      </div>
      {risk && <Panel title="Consolidated cross-broker risk" id="pf-risk">
        {risk.status !== "COMPLETE" && <div className="banner warn" role="status">Coverage is {risk.status}. Limits marked indeterminate could not be evaluated and are not passes. Missing: {(risk.coverage?.missing || []).concat(risk.flagship_missing_coverage || []).join(", ") || "see limits"}.</div>}
        <p>Gross exposure {inr(risk.pre?.gross_exposure_paise)}</p>
        <Table head={["Limit", "Scope", "State"]} empty="No limits reported."
          rows={(risk.pre?.limits || []).map((l: any) => [l.name, JSON.stringify(l.scope || {}), <Pill value={l.state} />])} />
      </Panel>}
    </>
  );
}

export function AgentWorkspace({ setDraft, go }: Ctx) {
  const [sid, setSid] = useState("");
  const [session, setSession] = useState<any>(null);
  const [text, setText] = useState("Research FIXCO and preview buying 10 shares at 123.60 in my zerodha paper account");
  const [turns, setTurns] = useState<any[]>([]);
  const act = useAction();
  useEffect(() => { api.post("/agent/sessions").then((s) => { setSid(s.session_id); setSession(s); }).catch(() => undefined); }, []);
  const send = (body: object, shown: string) => act.run(async () => {
    const m = await api.post(`/agent/sessions/${sid}/messages`, body);
    setTurns((t) => [...t, { you: shown, m }]);
  });
  const last = turns[turns.length - 1]?.m;
  return (
    <div className="layout-grid">
      <Panel title="Conversation" id="ag-chat">
        <ErrorBanner error={act.error} />
        <form className="form-grid" onSubmit={(e: FormEvent) => { e.preventDefault(); send({ text }, text); }}>
          <label htmlFor="ag-text">Request (one limit order, a company or market brief, a portfolio view, or a quote)
            <input id="ag-text" value={text} maxLength={1000} onChange={(e) => setText(e.target.value)} />
          </label>
          <div className="form-actions"><button className="primary" disabled={!sid || act.pending}>{act.pending ? "Working…" : "Send"}</button></div>
        </form>
        {turns.map((t, i) => (
          <div key={i} className="preview-box">
            <p><strong>You:</strong> {t.you}</p>
            <p><strong>Planner ({t.m.status}):</strong> {t.m.reply}</p>
          </div>
        ))}
        {last?.clarification?.options && <div className="form-actions" role="group" aria-label="Clarification options">
          {last.clarification.options.map((o: any) => (
            <button key={o.value} disabled={act.pending} onClick={() => send({ text: "", selections: { [last.clarification.field === "instrument" ? "listing_id" : last.clarification.field]: o.value } }, o.label)}>{o.label}</button>
          ))}
        </div>}
        {last?.draft && <div className="preview-box">
          <p><strong>Typed draft</strong> — not a proposal and not an order.</p>
          <dl><dt>Account</dt><dd>{last.draft.account_ref}</dd><dt>Listing</dt><dd>{last.draft.listing_id}</dd><dt>Side</dt><dd>{last.draft.side}</dd>
            <dt>Units</dt><dd>{qty(last.draft.quantity)}</dd><dt>Limit</dt><dd>{inr(last.draft.limit_paise)}</dd></dl>
          <button className="primary" onClick={() => { setDraft(last.draft); go("Approval ticket"); }}>Open in approval ticket</button>
        </div>}
        <p className="muted">The agent has {session?.write_tools?.length ?? 0} write tools. It cannot preview, approve or submit; those are your actions on the Approval ticket.</p>
      </Panel>
      <Panel title="Structured intent and evidence" id="ag-ev">
        {!last && <p>Nothing yet.</p>}
        {last && <>
          <p>Missing inputs: {last.missing_inputs.length ? last.missing_inputs.join(", ") : "none"}</p>
          <h3>Tool calls ({last.budget.tool_calls} of {last.budget.max_tool_calls})</h3>
          <ul className="checks-list">{last.tool_calls.map((c: any, i: number) => <li key={i} className={c.ok ? "ok" : "fail"}>{c.tool} {c.ok ? (c.evidence_hash ? short(c.evidence_hash, 22) : c.status || "") : `denied: ${c.error.code}`}</li>)}</ul>
          {last.evidence.map((e: any, i: number) => e.artifact ? (
            <div key={i} className="preview-box">
              <p><strong>{e.kind.replace("_", " ")} — {e.subject}</strong> (as of {ist(e.artifact.as_of)})</p>
              {e.artifact.warnings.map((w: string, j: number) => <div key={j} className="banner warn">{w}</div>)}
              <ul>{e.artifact.claims.map((c: any, j: number) => <li key={j}><Pill value={c.classification === "fact" ? "pass" : "warning"} label={c.classification} /> {c.claim}
                <br /><span className="muted">Source {c.source_revision || c.evidence_id}, published {c.published_at || NA}: “{c.source_passage}”</span></li>)}</ul>
              {e.artifact.unsupported_fields.length > 0 && <p className="muted">Not supported by any source: {e.artifact.unsupported_fields.join(", ")}</p>}
            </div>
          ) : <div key={i} className="preview-box"><p><strong>{e.kind} — {e.subject}</strong></p><Json value={e.quotes || e.portfolio} /></div>)}
          <h3>Intent</h3><Json value={last.intent} />
          <ul>{last.limitations.map((l: string, i: number) => <li key={i} className="muted">{l}</li>)}</ul>
        </>}
      </Panel>
    </div>
  );
}

export function ApprovalTicket({ draft, setDraft, tick, go }: Ctx) {
  const conns = useLoad(() => api.get("/connections"), []);
  const [form, setForm] = useState<any>({ account_ref: "acct_zerodha_main", symbol: "FIXCO", listing_id: "", side: "BUY", quantity: 10, limit: "123.60" });
  const [candidates, setCandidates] = useState<any[]>([]);
  const [current, setCurrent] = useState<any>(null);
  const [approval, setApproval] = useState<any>(null);
  const act = useAction();
  const list = useLoad(() => api.get("/proposals"), [tick, current?.proposal_id]);
  useEffect(() => {
    if (draft) { setForm({ account_ref: draft.account_ref, symbol: "", listing_id: draft.listing_id, side: draft.side, quantity: draft.quantity, limit: (draft.limit_paise / 100).toFixed(2), intent_id: draft.intent_id }); setDraft(null); }
  }, [draft, setDraft]);
  const paise = () => {
    const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(String(form.limit).trim());
    if (!m) throw Object.assign(new Error("Enter the limit in rupees with at most two decimals."), { code: "INVALID_INPUT" });
    return Number(m[1]) * 100 + Number((m[2] || "").padEnd(2, "0"));
  };
  const preview = () => act.run(async () => {
    setApproval(null); setCandidates([]);
    const body: any = { account_ref: form.account_ref, side: form.side, quantity: Number(form.quantity), order_type: "LIMIT", product: "DELIVERY", tif: "DAY", limit_paise: paise() };
    if (form.listing_id) body.listing_id = form.listing_id; else body.symbol = form.symbol;
    if (form.intent_id) body.intent_id = form.intent_id;
    try { setCurrent(await api.post("/proposals", body)); }
    catch (e: any) {
      if (e.code === "AMBIGUOUS_INSTRUMENT") setCandidates(e.detail?.candidates || []);
      if (e.result) setCurrent(e.result);
      throw e;
    }
  });
  const p = current?.proposal;
  const terms = p?.terms;
  const open = async (id: string) => act.run(async () => { setApproval(null); setCurrent(await api.get("/proposals/" + id)); });
  return (
    <>
      <ErrorBanner error={act.error} />
      <div className="layout-grid">
        <Panel title="Order ticket (LIMIT · DELIVERY · DAY only)" id="tk-form">
          <form className="form-grid" onSubmit={(e) => { e.preventDefault(); preview(); }}>
            <label htmlFor="tk-acct">Paper account
              <select id="tk-acct" value={form.account_ref} onChange={(e) => setForm({ ...form, account_ref: e.target.value })}>
                {(conns.data?.connections || []).filter((c: any) => c.paper_execution).map((c: any) => <option key={c.account_ref} value={c.account_ref}>{c.alias} ({c.status})</option>)}
              </select></label>
            <label htmlFor="tk-sym">Symbol or listing
              <input id="tk-sym" value={form.listing_id || form.symbol} onChange={(e) => {
                // A pasted listing id (fixture:NSE:CASH:EQ:FIXCO) is used as a listing; anything else is a symbol to resolve.
                const v = e.target.value.trim();
                const m = /^fixture:(.+)$/i.exec(v);
                setForm(m ? { ...form, symbol: "", listing_id: "fixture:" + m[1].toUpperCase() } : { ...form, symbol: v.toUpperCase(), listing_id: "" });
              }} /></label>
            <label htmlFor="tk-side">Side
              <select id="tk-side" value={form.side} onChange={(e) => setForm({ ...form, side: e.target.value })}><option>BUY</option><option>SELL</option></select></label>
            <label htmlFor="tk-qty">Quantity (units)
              <input id="tk-qty" inputMode="numeric" value={form.quantity} onChange={(e) => setForm({ ...form, quantity: e.target.value.replace(/\D/g, "") })} /></label>
            <label htmlFor="tk-limit">Limit price (₹)
              <input id="tk-limit" inputMode="decimal" value={form.limit} onChange={(e) => setForm({ ...form, limit: e.target.value })} /></label>
            <div className="form-actions"><button className="primary" disabled={act.pending}>{act.pending ? "Checking…" : "Preview"}</button></div>
          </form>
          {candidates.length > 0 && <div role="group" aria-label="Choose a listing">
            <p>This symbol is listed on more than one venue. Choose the listing:</p>
            <div className="form-actions">{candidates.map((c: any) => <button key={c.listing_id} onClick={() => setForm({ ...form, listing_id: c.listing_id })}>{c.exchange} · tick {inr(c.tick_paise)} · lot {c.lot_size}</button>)}</div>
          </div>}
        </Panel>
        <Panel title="Recent proposals" id="tk-list">
          <Table head={["Proposal", "Status", "Created"]} empty="No proposals yet."
            rows={(list.data?.proposals || []).slice(0, 8).map((x: any) => [<button onClick={() => open(x.proposal_id)}>{short(x.proposal_id, 18)}</button>,
              <><Pill value={x.status} />{x.replaces_order_id ? <span className="muted"> replaces {short(x.replaces_order_id, 14)}</span> : null}</>, ist(x.created_at)])} />
        </Panel>
      </div>
      {p && <Panel title={`Approval ticket — ${current.status.replace(/_/g, " ")}`} id="tk-ticket">
        {current.replaces_order_id && <div className="banner warn" role="status">Replacement for closed order {short(current.replaces_order_id, 22)}. These are new terms and need their own approval.</div>}
        {current.status === "REJECTED" && <div className="banner error" role="alert">Rejected. Nothing can be approved or dispatched.
          <ul>{(p.rejection_reasons || []).map((r: string, i: number) => <li key={i}>{r}</li>)}</ul></div>}
        {terms && <div className="preview-box">
          <dl>
            <dt>Account</dt><dd>{terms.account_ref} ({terms.broker})</dd>
            <dt>Listing</dt><dd>{terms.listing_id}</dd>
            <dt>Side · product · validity</dt><dd>{terms.side} · {terms.product} · {terms.tif}</dd>
            <dt>Units</dt><dd>{qty(terms.quantity)}</dd>
            <dt>Limit price</dt><dd>{inr(terms.limit_paise)}</dd>
            <dt>Notional</dt><dd>{inr(p.notional_paise)}</dd>
            <dt>Estimated charges</dt><dd>{inr(p.fee_estimate.total_paise)} (estimate) · ceiling {inr(terms.fee_ceiling_paise)}</dd>
            <dt>Route</dt><dd>{terms.route.broker} → {terms.route.exchange}</dd>
            <dt>Expires</dt><dd>{ist(terms.expires_at)}</dd>
            <dt>Terms hash</dt><dd><code>{p.terms_hash}</code></dd>
          </dl>
        </div>}
        <h3>Checks</h3>
        <ul className="checks-list">{p.decisions.map((d: any, i: number) => <li key={i} className={d.outcome === "pass" ? "ok" : "fail"}>
          <strong>{d.kind}</strong> — {d.outcome}{d.reasons.length ? ": " + d.reasons.join("; ") : ""} <span className="muted">[{short(d.evidence.id, 44)}]</span></li>)}</ul>
        <ul>{p.limitations.map((l: string, i: number) => <li key={i} className="muted">{l}</li>)}</ul>
        {current.status === "AWAITING_APPROVAL" && <div className="form-actions">
          <button className="primary" disabled={act.pending} onClick={() => act.run(async () => { setApproval(await api.post(`/proposals/${current.proposal_id}/approve`, { terms_hash: p.terms_hash }, newKey())); setCurrent(await api.get("/proposals/" + current.proposal_id)); })}>Approve these exact terms</button>
          <button disabled={act.pending} onClick={() => setCurrent(null)}>Reject (discard)</button>
        </div>}
        {current.status === "APPROVED" && approval && <div className="form-actions">
          <button className="primary" disabled={act.pending} onClick={() => act.run(async () => { await api.post("/orders", { proposal_id: current.proposal_id, approval_id: approval.approval_id }, newKey()); go("Orders and fills"); })}>Submit simulated order</button>
          <span className="muted">Approval {short(approval.approval_id, 18)} is single use and expires {ist(approval.expires_at)}.</span>
        </div>}
        {current.status === "APPROVED" && !approval && <p className="muted">Approved in another session; the approval receipt is not held here.</p>}
      </Panel>}
    </>
  );
}

export function Orders({ tick, go }: Ctx) {
  const orders = useLoad(() => api.get("/orders"), [tick]);
  const [sel, setSel] = useState("");
  const [newLimit, setNewLimit] = useState("");
  useEffect(() => { setNewLimit(""); }, [sel]);
  const replace = (o: any) => act.run(async () => {
    const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec((newLimit || (o.limit_paise / 100).toFixed(2)).trim());
    if (!m) throw Object.assign(new Error("Enter the new limit in rupees with at most two decimals."), { code: "INVALID_INPUT" });
    await api.post(`/orders/${o.order_id}/replace`, { expected_version: o.version, limit_paise: Number(m[1]) * 100 + Number((m[2] || "").padEnd(2, "0")) });
    go("Approval ticket");
  });
  const detail = useLoad(() => (sel ? api.get("/orders/" + sel) : Promise.resolve(null)), [sel, tick]);
  const act = useAction();
  const o = detail.data?.order;
  return (
    <>
      <ErrorBanner error={act.error || orders.error} />
      <Panel title="Blotter (simulated orders)" id="or-blotter" actions={<button onClick={orders.reload}>Refresh</button>}>
        <Table head={["Order", "Listing", "Side", "Units", "Limit", "Filled", "State"]} empty="No orders."
          rows={(orders.data?.orders || []).map((x: any) => [<button onClick={() => setSel(x.order_id)}>{short(x.order_id, 16)}</button>, listingLabel(x.listing_id), x.side,
            qty(x.quantity), inr(x.limit_paise), qty(x.cumulative_quantity), <Pill value={x.state} />])} />
      </Panel>
      {o && <div className="layout-grid">
        <Panel title={`Order ${short(o.order_id, 18)}`} id="or-detail" actions={["SUBMITTED", "PARTIALLY_FILLED", "QUEUED"].includes(o.state) ?
          <button className="danger" disabled={act.pending} onClick={() => act.run(async () => { await api.post(`/orders/${o.order_id}/cancel`, {}, newKey()); detail.reload(); orders.reload(); })}>Cancel remainder</button> : undefined}>
          {o.state === "UNKNOWN" && <div className="banner warn" role="status">Outcome unknown. The reservation is kept and the order is being reconciled from the matcher's evidence; it is not retried or rerouted automatically.</div>}
          <p><Pill value={o.state} /> {o.reason || ""}</p>
          <p>Filled {qty(o.cumulative_quantity)} of {qty(o.quantity)} · remaining {qty(o.remaining_quantity)} · reserved {inr(detail.data.reservation?.reserved_paise)}</p>
          <Table head={["Execution", "Units", "Price", "Time"]} empty="No fills."
            rows={detail.data.fills.map((f: any) => [short(f.execution_id, 26), qty(f.quantity), inr(f.price_paise), ist(f.executed_at)])} />
          <p className="muted">Fills are simulated by the paper matcher. They are not exchange executions.</p>
          {["CANCELLED", "REJECTED"].includes(o.state) && o.remaining_quantity > 0 && <form className="form-grid" id="or-replace" onSubmit={(e) => { e.preventDefault(); replace(o); }}>
            <p>Replace the unfilled {qty(o.remaining_quantity)} units with a new order. The new terms get their own preview and need their own approval; this order stays closed.</p>
            <label htmlFor="or-new-limit">New limit price (₹)
              <input id="or-new-limit" inputMode="decimal" value={newLimit || (o.limit_paise / 100).toFixed(2)} onChange={(e) => setNewLimit(e.target.value)} /></label>
            <div className="form-actions"><button disabled={act.pending}>{act.pending ? "Checking…" : "Preview replacement"}</button></div>
          </form>}
          {["SUBMITTED", "PARTIALLY_FILLED", "QUEUED", "CANCEL_PENDING"].includes(o.state) && <p className="muted">To change the price or size, cancel the remainder first. A working order is never modified in place.</p>}
        </Panel>
        <Panel title="Lifecycle timeline" id="or-timeline">
          <ul className="checks-list">{detail.data.events.map((e: any) => <li key={e.version} className={["REJECTED", "UNKNOWN"].includes(e.state) ? "fail" : "ok"}>
            v{e.version} {e.state} · filled {qty(e.cumulative_quantity)} · {ist(e.occurred_at)}{e.native_state ? ` · ${e.native_state}` : ""}{e.reason ? ` — ${e.reason}` : ""}</li>)}</ul>
          <Json value={o.native} />
        </Panel>
      </div>}
    </>
  );
}
