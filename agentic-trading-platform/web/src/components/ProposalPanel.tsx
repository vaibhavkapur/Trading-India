import { useEffect, useState } from "react";

import { ApiError, type Api } from "../api";
import { formatInr, formatIst } from "../format";
import { termsCanonical, verifyTerms, type Verification } from "../terms";
import type { OrderProposal, PaperExecution, ProposalView, Reconstruction } from "../types";
import { AuditTrail } from "./AuditTrail";

interface Props {
  api: Api;
  view: ProposalView;
  /** Why nothing may be approved or sent right now, or `null`. */
  blockedReason: string | null;
  /** The approval token for this proposal, if this tab obtained one. */
  token: string | null;
  onToken: (proposalId: string, token: string | null) => void;
  onChanged: () => void;
  onRevise: (view: ProposalView) => void;
}

/** Gate answers after which the approval can never be redeemed. */
const TOKEN_IS_DEAD = new Set([
  "APPROVAL_CONSUMED",
  "APPROVAL_REVOKED",
  "APPROVAL_EXPIRED",
  "APPROVAL_INVALID",
  "APPROVAL_PROPOSAL_MISMATCH",
  "PROPOSAL_EXPIRED",
]);

/** Identifies the hashed terms of a proposal and the hash claimed for them. */
function termsKey(p: OrderProposal): string {
  try {
    return `${termsCanonical(p)}\nclaimed=${String(p.terms_hash)}`;
  } catch (error) {
    return `invalid: ${error instanceof Error ? error.message : "unknown"}\nclaimed=${String(p.terms_hash)}`;
  }
}

function explain(error: unknown): string {
  if (error instanceof ApiError) {
    const failed = error.violations.length ? ` Failed checks: ${error.violations.join(", ")}.` : "";
    return `${error.message} (${error.code})${failed}`;
  }
  return "Something went wrong in the console.";
}

export function ProposalPanel({ api, view, blockedReason, token, onToken, onChanged, onRevise }: Props) {
  const p = view.proposal;
  const decision = view.decision;
  const [checked, setChecked] = useState<{ key: string; result: Verification } | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [working, setWorking] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [execution, setExecution] = useState<PaperExecution | null>(view.execution);
  const [trail, setTrail] = useState<Reconstruction | null>(null);
  const [trailError, setTrailError] = useState<string | null>(null);

  // Hash the terms exactly as they are about to be shown. A result is kept
  // together with the terms it was computed for and is used only while those
  // are still the terms on screen, so a refreshed view with the same terms
  // stays verified and a view with different terms is never treated as such.
  const key = termsKey(p);
  useEffect(() => {
    let current = true;
    void verifyTerms(p).then((result) => {
      if (current) setChecked({ key, result });
    });
    return () => {
      current = false;
    };
    // Depends on `key` rather than `p`: the key covers every field of `p`
    // that verification reads, and does not change when a refresh returns
    // the same terms in a new object.
  }, [key]);
  const verification = checked?.key === key ? checked.result : null;

  useEffect(() => {
    setExecution(view.execution);
  }, [view.execution]);

  const verified = verification?.state === "verified" ? verification.hash : null;
  const awaiting = view.status === "AWAITING_APPROVAL" && decision?.result === "ALLOW";
  const canDecide = awaiting && verified !== null && blockedReason === null && !working;
  const failedChecks = decision?.checks.filter((check) => !check.passed) ?? [];

  const run = async (action: () => Promise<void>) => {
    setWorking(true);
    setActionError(null);
    try {
      await action();
    } catch (error) {
      setActionError(explain(error));
      if (error instanceof ApiError && TOKEN_IS_DEAD.has(error.code)) onToken(p.proposal_id, null);
    } finally {
      setWorking(false);
      onChanged();
    }
  };

  const decide = (choice: "APPROVE" | "REJECT") =>
    run(async () => {
      if (verified === null) return;
      // The hash sent is the one computed from the terms on screen.
      const response = await api.decide(p.proposal_id, verified, choice);
      if (choice === "APPROVE" && response.approval_token) onToken(p.proposal_id, response.approval_token);
      setConfirmed(false);
    });

  const execute = () =>
    run(async () => {
      if (token === null || verified === null) return;
      try {
        setExecution(await api.execute(p.proposal_id, token, verified));
        onToken(p.proposal_id, null);
      } catch (error) {
        // If an earlier attempt got through but its answer was lost, the gate
        // refuses this one and names the execution the approval produced.
        // Show that execution; the order is never sent a second time.
        const earlier = error instanceof ApiError && error.code === "APPROVAL_CONSUMED" ? error.details?.execution_id : null;
        if (typeof earlier !== "string") throw error;
        setExecution(await api.execution(earlier));
        onToken(p.proposal_id, null);
      }
    });

  const checkStatus = () =>
    run(async () => {
      if (execution) setExecution(await api.execution(execution.execution_id));
    });

  const loadTrail = async () => {
    setTrailError(null);
    try {
      setTrail(await api.reconstruct(p.proposal_id));
    } catch (error) {
      setTrail(null);
      setTrailError(explain(error));
    }
  };

  return (
    <section className="card" aria-label="Proposal">
      <h2>
        Proposal <span className={`pill ${view.status.toLowerCase()}`}>{view.status.replaceAll("_", " ")}</span>
      </h2>

      <dl className="terms">
        <dt>Order</dt>
        <dd className="headline">
          {p.side} {p.quantity} × {p.instrument.instrument_key}
        </dd>
        <dt>Instrument</dt>
        <dd>
          {/* The name comes from an instrument master. It is displayed as text and never interpreted. */}
          <span className="untrusted">{p.instrument.name}</span>
          <span className="muted">
            {" "}
            · {p.instrument.exchange} {p.instrument.segment} · ISIN {p.instrument.isin ?? "none"} · lot {p.instrument.lot_size}
          </span>
        </dd>
        <dt>Product</dt>
        <dd>{p.product === "CNC" ? "CNC (delivery)" : p.product === "MIS" ? "MIS (intraday)" : p.product}</dd>
        <dt>Type</dt>
        <dd>
          {p.order_type}, {p.validity}
        </dd>
        <dt>Limit price</dt>
        <dd>
          {p.limit_price_paise === null ? "none (market)" : formatInr(p.limit_price_paise)}
          <span className="muted"> · basis {p.price_basis}</span>
        </dd>
        <dt>Order value</dt>
        <dd>{formatInr(p.notional_paise)}</dd>
        <dt>Estimated charges</dt>
        <dd>
          {decision?.charges ? formatInr(decision.charges.total_paise) : "unknown"}
          {decision?.charges?.synthetic && <span className="muted"> · synthetic fee schedule, not a broker's</span>}
        </dd>
        <dt>Priced from</dt>
        <dd>
          last {formatInr(p.reference_quote.ltp_paise)}, bid {formatInr(p.reference_quote.bid_paise)}, ask{" "}
          {formatInr(p.reference_quote.ask_paise)}
          <span className="muted">
            {" "}
            · exchange time {formatIst(p.reference_quote.exchange_ts)} · received {formatIst(p.reference_quote.received_at)} ·{" "}
            {p.reference_quote.source}
          </span>
        </dd>
        <dt>Expires</dt>
        <dd>{formatIst(p.expires_at)}</dd>
        <dt>Account</dt>
        <dd>
          {p.account_id} <span className="muted">· {p.mode} mode</span>
        </dd>
        <dt>Proposal id</dt>
        <dd>
          <code>{p.proposal_id}</code>
          {p.supersedes && (
            <span className="muted">
              {" "}
              · replaces <code>{p.supersedes}</code>
            </span>
          )}
        </dd>
        <dt>Terms hash</dt>
        <dd>
          <code className="hash">{p.terms_hash}</code>
        </dd>
      </dl>

      {verification === null && <p className="muted">Checking that these terms match the hash…</p>}
      {verification?.state === "verified" && (
        <p className="ok">The terms shown above hash to exactly this value. Approving approves these terms and no others.</p>
      )}
      {verification?.state === "mismatch" && (
        <p className="alert" role="alert">
          The terms shown above do not match the hash reported by the gate (computed <code>{verification.computed}</code>). This
          proposal cannot be approved from this console.
        </p>
      )}
      {verification?.state === "error" && (
        <p className="alert" role="alert">
          The terms could not be verified: {verification.message}. This proposal cannot be approved from this console.
        </p>
      )}

      <h3>Policy checks</h3>
      {decision ? (
        <>
          <p>
            <b>{decision.result}</b> — {decision.checks.length - failedChecks.length} of {decision.checks.length} checks passed (
            {decision.stage.replaceAll("_", " ").toLowerCase()}, policy {decision.policy_id} {decision.policy_version}).
          </p>
          {failedChecks.length > 0 && (
            <ul className="checks failed">
              {failedChecks.map((check) => (
                <li key={check.code}>
                  <b>{check.code}</b>: {check.detail}
                  {check.observed && ` — observed ${check.observed}`}
                  {check.limit && `, limit ${check.limit}`}
                </li>
              ))}
            </ul>
          )}
          <details>
            <summary>All {decision.checks.length} checks</summary>
            <ul className="checks">
              {decision.checks.map((check) => (
                <li key={check.code} className={check.passed ? "pass" : "fail"}>
                  <span aria-hidden="true">{check.passed ? "✓" : "✗"}</span> <b>{check.code}</b>{" "}
                  <span className="muted">
                    {check.detail}
                    {check.observed && ` · observed ${check.observed}`}
                    {check.limit && ` · limit ${check.limit}`}
                  </span>
                </li>
              ))}
            </ul>
          </details>
        </>
      ) : (
        <p className="muted">No policy decision is recorded for this proposal.</p>
      )}

      <details>
        <summary>Research evidence (hashed as {p.evidence_digest.slice(0, 19)}…)</summary>
        <p className="muted">
          What the agent read before proposing. Text inside it, such as instrument names, is data from tools and is shown
          verbatim.
        </p>
        <pre className="evidence">{JSON.stringify(p.evidence, null, 2)}</pre>
      </details>

      <h3>Your decision</h3>
      {view.status === "POLICY_DENIED" && <p>This proposal failed policy checks and cannot be approved.</p>}
      {awaiting && (
        <div className="decision">
          {blockedReason && <p className="muted">{blockedReason}</p>}
          <label className="confirm">
            <input
              type="checkbox"
              checked={confirmed}
              disabled={!canDecide}
              onChange={(event) => setConfirmed(event.target.checked)}
            />
            <span>
              I have read the terms above: {p.side} {p.quantity} {p.instrument.instrument_key}, {p.product},{" "}
              {p.limit_price_paise === null ? "market" : `limit ${formatInr(p.limit_price_paise)}`}, value{" "}
              {formatInr(p.notional_paise)}.
            </span>
          </label>
          <div className="actions">
            <button type="button" disabled={!canDecide || !confirmed} onClick={() => void decide("APPROVE")}>
              Approve these exact terms
            </button>
            <button type="button" className="secondary" disabled={!canDecide} onClick={() => void decide("REJECT")}>
              Reject
            </button>
          </div>
          <p className="muted">Approving does not place the order. It issues a one-use approval that you then send yourself.</p>
        </div>
      )}
      {view.status === "APPROVED" && !execution && (
        <div className="decision">
          {token ? (
            <>
              <p>
                Approved by {view.approval?.approver_id ?? "you"}. The approval is valid until{" "}
                {formatIst(view.approval?.expires_at)} and can be used once. The gate runs every check again before sending.
              </p>
              <div className="actions">
                <button type="button" disabled={working || blockedReason !== null || verified === null} onClick={() => void execute()}>
                  Send to the paper venue
                </button>
              </div>
            </>
          ) : (
            <p>
              This proposal is approved, but the one-use approval token was held only in the memory of the tab that approved it
              and is not available here. It cannot be sent from this tab. Revise the request to get a fresh proposal.
            </p>
          )}
        </div>
      )}
      {view.status === "SUBMITTED" && (
        <p>
          Approved by {view.approval?.approver_id ?? "the account owner"}. The approval has been used, so this proposal cannot be
          approved or sent again.
        </p>
      )}
      {(view.status === "REJECTED" || view.status === "SUPERSEDED" || view.status === "EXPIRED") && (
        <p>
          This proposal is {view.status.toLowerCase()}
          {view.superseded_by && (
            <>
              {" "}
              by <code>{view.superseded_by}</code>
            </>
          )}
          . It can no longer be approved or sent.
        </p>
      )}
      {actionError && (
        <p className="alert" role="alert">
          {actionError}
        </p>
      )}

      {execution && (
        <div className="execution" aria-live="polite">
          <h3>Paper execution</h3>
          {execution.outcome === "UNKNOWN" ? (
            <p className="alert" role="alert">
              The venue did not confirm whether it accepted this order. It has not been sent again, and must not be. Check its
              status instead.
            </p>
          ) : null}
          <p>
            <b>
              {execution.outcome} · {execution.status}
            </b>{" "}
            — {execution.side} {execution.quantity} {execution.instrument_key}, filled {execution.filled_quantity}
            {execution.avg_fill_price_paise !== null && ` at ${formatInr(execution.avg_fill_price_paise)}`}
            {execution.charges_paise !== null && `, charges ${formatInr(execution.charges_paise)}`}.
          </p>
          <p className="muted">
            {execution.environment} · venue order {execution.venue_order_id ?? "none"} · client order {execution.client_order_id}{" "}
            · submitted {formatIst(execution.submitted_at)}
            {execution.reject_reason && ` · reason: ${execution.reject_reason}`}
          </p>
          {execution.outcome === "UNKNOWN" && (
            <button type="button" className="secondary" disabled={working} onClick={() => void checkStatus()}>
              Check status
            </button>
          )}
        </div>
      )}

      <div className="actions footer">
        {/* The gate refuses to replace a proposal that was submitted or already replaced. */}
        {view.status !== "SUBMITTED" && view.status !== "SUPERSEDED" && (
          <button type="button" className="secondary" onClick={() => onRevise(view)}>
            Revise this request
          </button>
        )}
        <button type="button" className="secondary" onClick={() => void loadTrail()}>
          {trail ? "Reload audit trail" : "Show audit trail"}
        </button>
      </div>
      {trailError && (
        <p className="alert" role="alert">
          {trailError}
        </p>
      )}
      {trail && <AuditTrail trail={trail} />}
    </section>
  );
}
