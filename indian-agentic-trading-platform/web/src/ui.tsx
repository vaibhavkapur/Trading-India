// Shared presentational helpers. Unknown values render as "Unavailable", never as zero.
import { ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import { formatINRPaise } from "./vendor/trading-terminal/format-inr-paise.js";

export const NA = "Unavailable";

export const inr = (p: unknown): string => (typeof p === "number" && Number.isFinite(p) ? formatINRPaise(p) : NA);
export const qty = (n: unknown): string => (typeof n === "number" ? new Intl.NumberFormat("en-IN").format(n) : NA);
export const microInr = (s: unknown): string => (typeof s === "string" ? "₹" + s : NA);
export const short = (s: unknown, n = 14): string => (typeof s === "string" ? (s.length > n ? s.slice(0, n) + "…" : s) : NA);
export const listingLabel = (id: string): string => {
  const p = id.split(":");
  return p.length === 5 ? `${p[4]} · ${p[1]}` : id;
};
export const ist = (iso: unknown): string => {
  if (typeof iso !== "string") return NA;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return NA;
  return d.toLocaleTimeString("en-IN", { timeZone: "Asia/Kolkata", hour12: false }) + " IST";
};

const PILL: Record<string, string> = {
  fresh: "FRESH", pass: "ALLOWED", active: "CONNECTED", ok: "CONNECTED", FILLED: "FILLED", SUBMITTED: "ACKNOWLEDGED", succeeded: "FILLED",
  INTEGRATED: "CONNECTED", AWAITING_APPROVAL: "PRE_OPEN", APPROVED: "OPEN", CONSUMED: "FILLED", QUEUED: "PRE_OPEN", PARTIALLY_FILLED: "DELAYED",
  CANCEL_PENDING: "DELAYED", missing_side: "DELAYED", queued: "PRE_OPEN", running: "DELAYED", warning: "DELAYED", unavailable: "DELAYED",
  PARTIAL: "DELAYED", reviewed: "OPEN", info: "OPEN", open: "DELAYED", INDETERMINATE: "DELAYED",
};
export function Pill({ value, label }: { value: unknown; label?: string }) {
  const v = String(value ?? "unknown");
  return <span className={"pill " + (PILL[v] || "STALE")}>{label || v.replace(/_/g, " ")}</span>;
}

export function Panel({ title, actions, children, id }: { title: string; actions?: ReactNode; children: ReactNode; id?: string }) {
  return (
    <section className="panel" aria-labelledby={id}>
      <div className="panel-header">
        <h2 id={id}>{title}</h2>
        <div className="form-actions">{actions}</div>
      </div>
      {children}
    </section>
  );
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="stat-card">
      <small>{label}</small>
      <strong>{value}</strong>
      {hint && <small>{hint}</small>}
    </div>
  );
}

export function ErrorBanner({ error }: { error: unknown }) {
  if (!error) return null;
  const e = error as ApiError;
  const reasons = (e.detail as any)?.reasons as string[] | undefined;
  return (
    <div className="banner error" role="alert">
      <strong>{e.code || "Error"}</strong>: {e.message || String(error)}
      {reasons && <ul>{reasons.map((r, i) => <li key={i}>{r}</li>)}</ul>}
    </div>
  );
}

export function Table({ head, rows, empty }: { head: ReactNode[]; rows: ReactNode[][]; empty: string }) {
  return (
    <div className="table-wrap">
      <table>
        <thead><tr>{head.map((h, i) => <th key={i} scope="col">{h}</th>)}</tr></thead>
        <tbody>
          {rows.length === 0 && <tr><td colSpan={head.length}>{empty}</td></tr>}
          {rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}
        </tbody>
      </table>
    </div>
  );
}

// Collapsible JSON view for evidence and research results.
export function Json({ value, open }: { value: unknown; open?: boolean }) {
  if (value === null || value === undefined) return <span className="muted">{NA}</span>;
  if (typeof value !== "object") return <code>{String(value)}</code>;
  const entries = Array.isArray(value) ? value.map((v, i) => [String(i), v] as const) : Object.entries(value as object);
  if (entries.length === 0) return <code>{Array.isArray(value) ? "[]" : "{}"}</code>;
  return (
    <details open={open} className="json">
      <summary>{Array.isArray(value) ? `list of ${entries.length}` : `${entries.length} fields`}</summary>
      <ul>
        {entries.slice(0, 200).map(([k, v]) => <li key={k}><span className="muted">{k}: </span><Json value={v} /></li>)}
        {entries.length > 200 && <li className="muted">… {entries.length - 200} more</li>}
      </ul>
    </details>
  );
}

// Loads data, exposes reload, and keeps the last good value while reloading.
export function useLoad<T>(loader: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const alive = useRef(true);
  const reload = useCallback(async () => {
    setLoading(true);
    try {
      const d = await loader();
      if (alive.current) { setData(d); setError(null); }
    } catch (e) {
      if (alive.current) setError(e);
    } finally {
      if (alive.current) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => { alive.current = true; reload(); return () => { alive.current = false; }; }, [reload]);
  return { data, error, loading, reload };
}

// Runs one user action with pending / error state. The button stays disabled while pending.
export function useAction() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const run = async <T,>(f: () => Promise<T>): Promise<T | undefined> => {
    setPending(true); setError(null);
    try { return await f(); } catch (e) { setError(e); return undefined; } finally { setPending(false); }
  };
  return { pending, error, run, clear: () => setError(null) };
}
