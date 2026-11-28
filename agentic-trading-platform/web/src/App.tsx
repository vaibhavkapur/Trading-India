import { useCallback, useEffect, useState } from "react";

import { ApiError, type Api } from "./api";
import { ProposalPanel } from "./components/ProposalPanel";
import { RequestPanel } from "./components/RequestPanel";
import { formatInr, formatIst } from "./format";
import type { AgentOutcome, GateHealth, ProposalView, Selections } from "./types";

/** Why approvals are unavailable, or `null` if the gate is in the one state this console trusts. */
export function tradingBlockedReason(health: GateHealth | null, healthError: string | null): string | null {
  if (healthError) return `The policy gate cannot be reached (${healthError}). Nothing can be approved.`;
  if (!health) return "Checking the policy gate…";
  if (health.mode !== "fixture" || health.environment !== "PAPER_SIMULATED") {
    return `The gate reports mode "${health.mode}" and environment "${health.environment}". This console only works with a fixture-mode paper gate, so approvals are disabled.`;
  }
  if (health.status !== "ok" || !health.audit.ok) {
    return "The gate reports a problem with its audit log. Approvals are disabled until it is healthy.";
  }
  if (health.kill_switch) return "The kill switch is on. No order can be approved or sent until it is released.";
  return null;
}

function describeError(error: unknown): string {
  if (error instanceof ApiError) return `${error.message} (${error.code})`;
  return "Something went wrong in the console.";
}

export function App({ api }: { api: Api }) {
  const [health, setHealth] = useState<GateHealth | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [proposals, setProposals] = useState<ProposalView[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);

  const [text, setText] = useState("");
  const [selections, setSelections] = useState<Selections>({});
  const [supersedes, setSupersedes] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<AgentOutcome | null>(null);
  const [busy, setBusy] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [switchError, setSwitchError] = useState<string | null>(null);

  // Approval tokens live here and nowhere else: not in storage, not in the URL.
  // Reloading the page forgets them, which is the safe direction.
  const [tokens, setTokens] = useState<Record<string, string>>({});

  const refresh = useCallback(async () => {
    try {
      setHealth(await api.health());
      setHealthError(null);
    } catch (error) {
      setHealth(null);
      setHealthError(error instanceof ApiError ? error.code : "error");
    }
    try {
      setProposals(await api.proposals());
    } catch {
      // The banner already says the gate is unreachable; keep what is shown.
    }
  }, [api]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const submit = useCallback(
    async (requestText: string, requestSelections: Selections) => {
      setBusy(true);
      setRequestError(null);
      try {
        const result = await api.submitIntent({ text: requestText, selections: requestSelections, supersedes });
        setOutcome(result);
        if (result.proposal) {
          setSelectedId(result.proposal.proposal.proposal_id);
          setSupersedes(null);
        }
      } catch (error) {
        setOutcome(null);
        setRequestError(describeError(error));
      } finally {
        setBusy(false);
        await refresh();
      }
    },
    [api, refresh, supersedes],
  );

  const changeText = (value: string) => {
    setText(value);
    // A selection answers a question about one particular request.
    setSelections({});
    setOutcome(null);
  };

  const choose = (field: "instrument" | "product", value: string) => {
    const next: Selections = field === "instrument" ? { ...selections, instrument_key: value } : { ...selections, product: value };
    setSelections(next);
    void submit(text, next);
  };

  const toggleKillSwitch = async (active: boolean) => {
    setSwitchError(null);
    try {
      await api.killSwitch(active);
    } catch (error) {
      setSwitchError(describeError(error));
    }
    await refresh();
  };

  const selected =
    proposals.find((p) => p.proposal.proposal_id === selectedId) ??
    (outcome?.proposal?.proposal.proposal_id === selectedId ? outcome.proposal : null);
  const blocked = tradingBlockedReason(health, healthError);

  return (
    <div className="page">
      <header className="banner" role="banner">
        <strong>FIXTURE MODE</strong>
        <span>Synthetic instruments, quotes and holdings. Simulated paper venue. No real order can be placed from here.</span>
      </header>

      <section className="status" aria-label="Policy gate status">
        {health ? (
          <>
            <span>
              Gate <b>{health.status}</b> · mode <b>{health.mode}</b> · {health.environment}
            </span>
            <span>
              Policy {health.policy_id} {health.policy_version}
            </span>
            <span>
              Gate clock {formatIst(health.now)} ({health.clock_kind})
            </span>
            <span>Audit log {health.audit.ok ? "intact" : "BROKEN"} · {health.audit.events} events</span>
            <button
              type="button"
              className={health.kill_switch ? "secondary" : "danger"}
              onClick={() => void toggleKillSwitch(!health.kill_switch)}
            >
              {health.kill_switch ? "Release kill switch" : "Stop all orders (kill switch)"}
            </button>
          </>
        ) : (
          <span>{healthError ? "Policy gate unreachable" : "Checking the policy gate…"}</span>
        )}
        <button type="button" className="secondary" onClick={() => void refresh()}>
          Refresh
        </button>
      </section>
      {blocked && (
        <p className="alert" role="alert">
          {blocked}
        </p>
      )}
      {switchError && (
        <p className="alert" role="alert">
          {switchError}
        </p>
      )}

      <main className="columns">
        <div className="column">
          <RequestPanel
            text={text}
            busy={busy}
            supersedes={supersedes}
            outcome={outcome}
            error={requestError}
            selections={selections}
            onText={changeText}
            onSubmit={() => void submit(text, selections)}
            onChoose={choose}
            onCancelRevision={() => setSupersedes(null)}
          />

          <section className="card" aria-label="Proposals">
            <h2>Proposals at the gate</h2>
            {proposals.length === 0 ? (
              <p className="muted">None yet.</p>
            ) : (
              <ul className="proposal-list">
                {[...proposals].reverse().map((view) => {
                  const p = view.proposal;
                  return (
                    <li key={p.proposal_id}>
                      <button
                        type="button"
                        className={p.proposal_id === selectedId ? "row selected" : "row"}
                        onClick={() => setSelectedId(p.proposal_id)}
                      >
                        <span>
                          {p.side} {p.quantity} {p.instrument.instrument_key} {p.product}
                        </span>
                        <span>{formatInr(p.notional_paise)}</span>
                        <span className={`pill ${view.status.toLowerCase()}`}>{view.status.replaceAll("_", " ")}</span>
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </div>

        <div className="column">
          {selected ? (
            <ProposalPanel
              key={selected.proposal.proposal_id}
              api={api}
              view={selected}
              blockedReason={blocked}
              token={tokens[selected.proposal.proposal_id] ?? null}
              onToken={(proposalId, token) =>
                setTokens((current) => {
                  const next = { ...current };
                  if (token === null) delete next[proposalId];
                  else next[proposalId] = token;
                  return next;
                })
              }
              onChanged={() => void refresh()}
              onRevise={(view) => {
                const original = view.proposal.evidence?.request_text;
                setText(typeof original === "string" ? original : "");
                setSelections({});
                setOutcome(null);
                setSupersedes(view.proposal.proposal_id);
              }}
            />
          ) : (
            <section className="card">
              <h2>Proposal</h2>
              <p className="muted">Describe an order on the left, or pick a proposal from the list.</p>
            </section>
          )}
        </div>
      </main>
    </div>
  );
}
