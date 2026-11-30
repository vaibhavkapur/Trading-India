import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, loadCsrf, setCsrf } from "./api";
import { ErrorBanner, ist, Pill } from "./ui";
import { AgentWorkspace, ApprovalTicket, Ctx, MarketWatch, Orders, Overview, Portfolio } from "./views-trade";
import { Connections, Operations, OptionsLab, QuantResearch } from "./views-ops";

const TABS: [string, (c: Ctx) => JSX.Element][] = [
  ["Overview", Overview], ["Market watch", MarketWatch], ["Portfolio", Portfolio], ["Agent workspace", AgentWorkspace],
  ["Approval ticket", ApprovalTicket], ["Orders and fills", Orders], ["Quant research", QuantResearch], ["Options lab", OptionsLab],
  ["Operations", Operations], ["Connections", Connections],
];

function Login({ onDone }: { onDone: () => void }) {
  const [user, setUser] = useState("usr_demo");
  const [code, setCode] = useState("");
  const [error, setError] = useState<unknown>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    try {
      const r = await api.post("/session", { user_id: user, login_code: code });
      setCsrf(r.csrf_token);
      onDone();
    } catch (err) { setError(err); }
  };
  return (
    <main className="auth-gate" id="main">
      <h1>Indian Agentic Trading Platform</h1>
      <p>Synthetic fixture workstation. No real broker account is connected and no live order can be placed.</p>
      <ErrorBanner error={error} />
      <form className="form-grid" onSubmit={submit}>
        <label htmlFor="lg-user">Fixture user
          <select id="lg-user" value={user} onChange={(e) => setUser(e.target.value)}>
            <option value="usr_demo">usr_demo — owner and operator</option>
            <option value="usr_viewer">usr_viewer — viewer</option>
            <option value="usr_other">usr_other — owner of another workspace</option>
          </select></label>
        <label htmlFor="lg-code">Login code (printed by “make up”)
          <input id="lg-code" type="password" autoComplete="off" value={code} onChange={(e) => setCode(e.target.value)} /></label>
        <div className="form-actions"><button className="primary">Sign in</button></div>
      </form>
    </main>
  );
}

export default function App() {
  const [me, setMe] = useState<any>(undefined);
  const [status, setStatus] = useState<any>(null);
  const [tab, setTab] = useState("Overview");
  const [tick, setTick] = useState(0);
  const [draft, setDraft] = useState<any>(null);
  const [stream, setStream] = useState("connecting");
  const cursor = useRef("0");

  const whoami = useCallback(async () => {
    loadCsrf();
    try { setMe((await api.get("/session")).principal); } catch { setMe(null); }
  }, []);
  const reloadStatus = useCallback(async () => {
    try { setStatus(await api.get("/status")); setTick((t) => t + 1); }
    catch (e) { if ((e as ApiError).status === 401) setMe(null); }
  }, []);
  useEffect(() => { whoami(); }, [whoami]);
  useEffect(() => { if (me) reloadStatus(); }, [me, reloadStatus]);

  // Resumable event stream: reconnects with the last cursor; a resnapshot event reloads everything.
  useEffect(() => {
    if (!me) return;
    let es: EventSource | null = null;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    let pending: ReturnType<typeof setTimeout> | undefined;
    // A burst of events (a replayed backlog, a run of fills) causes one reload, not one per event.
    const refreshSoon = () => { clearTimeout(pending); pending = setTimeout(reloadStatus, 400); };
    const connect = () => {
      es = new EventSource("/api/v1/events?after=" + cursor.current);
      es.onopen = () => setStream("live");
      es.onmessage = (m) => { cursor.current = m.lastEventId || cursor.current; refreshSoon(); };
      es.addEventListener("resnapshot", () => { cursor.current = "0"; reloadStatus(); });
      es.addEventListener("unauthenticated", () => { setMe(null); });
      es.onerror = () => { setStream("reconnecting"); es?.close(); if (!stopped) timer = setTimeout(connect, 1500); };
    };
    connect();
    return () => { stopped = true; clearTimeout(timer); clearTimeout(pending); es?.close(); };
  }, [me, reloadStatus]);

  if (me === undefined) return <main className="auth-gate" id="main"><p>Loading…</p></main>;
  if (me === null) return <Login onDone={whoami} />;
  if (!status) return <main className="auth-gate" id="main"><p>Loading status…</p></main>;
  const View = TABS.find(([n]) => n === tab)![1];
  const ctx: Ctx = { status, reloadStatus, tick, go: setTab, draft, setDraft };
  return (
    <>
      <header className="topbar">
        <div className="brand"><span className="brand-badge">IATP</span> Indian Agentic Trading Platform</div>
        <div className="status-bar" role="status" aria-label="Session status">
          <Pill value={status.mode === "fixture" ? "queued" : "warning"} label={status.mode === "fixture" ? "FIXTURE · synthetic" : "PAPER · simulated"} />
          <Pill value="DENIED" label="no live execution" />
          {status.kill_switch.active && <Pill value="DENIED" label="KILL SWITCH ACTIVE" />}
          <Pill value={stream === "live" ? "pass" : "warning"} label={"events " + stream} />
          <span>{ist(status.virtual_now)}</span>
          <span>{me.user_id} · {me.workspace_id}</span>
          <button onClick={async () => { try { await api.del("/session"); } finally { setMe(null); } }}>Sign out</button>
        </div>
      </header>
      <nav className="tabs" aria-label="Views">
        {TABS.map(([n]) => <button key={n} className={n === tab ? "active" : ""} aria-current={n === tab ? "page" : undefined} onClick={() => setTab(n)}>{n}</button>)}
      </nav>
      <main className="workspace" id="main"><View {...ctx} /></main>
    </>
  );
}
