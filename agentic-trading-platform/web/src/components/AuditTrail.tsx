import { formatIst } from "../format";
import type { Reconstruction } from "../types";

/** The gate's reconstruction of one proposal from its append-only, hash-chained log. */
export function AuditTrail({ trail }: { trail: Reconstruction }) {
  const sound = trail.complete && trail.chain.ok && trail.evidence_digest_matches && trail.terms_hash_matches;
  return (
    <div className="audit">
      <h3>Audit trail</h3>
      <p className={sound ? "ok" : "alert"} role={sound ? undefined : "alert"}>
        {sound
          ? `Reconstructed from the audit log alone: complete, hash chain verified over ${trail.chain.events} events, evidence and terms match their recorded hashes.`
          : "This record does not fully reconstruct. See the gaps below before relying on it."}
      </p>
      {trail.gaps.length > 0 && (
        <ul className="checks failed">
          {trail.gaps.map((gap) => (
            <li key={gap}>{gap}</li>
          ))}
        </ul>
      )}
      {trail.intent && (
        <p>
          Request as typed: <q className="untrusted">{trail.intent.request_text}</q>{" "}
          <span className="muted">· planner {trail.intent.planner}</span>
        </p>
      )}
      <ul className="checks">
        {trail.decisions.map((entry) => (
          <li key={entry.decision.decision_id}>
            <b>{entry.decision.stage.replaceAll("_", " ")}</b>: {entry.decision.result}
            {entry.decision.violations.length > 0 && ` (${entry.decision.violations.join(", ")})`}{" "}
            <span className="muted">
              · {formatIst(entry.decision.evaluated_at)} ·{" "}
              {entry.replay_available
                ? entry.replay_matches
                  ? "replayed from recorded inputs: same result"
                  : "REPLAY DIFFERS"
                : "inputs not available for replay"}
            </span>
          </li>
        ))}
      </ul>
      {trail.approval && (
        <p>
          Approved by <b>{trail.approval.approver_id}</b> at {formatIst(trail.approval.issued_at)} for{" "}
          <code className="hash">{trail.approval.terms_hash}</code>
        </p>
      )}
      <table>
        <thead>
          <tr>
            <th scope="col">#</th>
            <th scope="col">Time (IST)</th>
            <th scope="col">Actor</th>
            <th scope="col">Event</th>
          </tr>
        </thead>
        <tbody>
          {trail.timeline.map((event) => (
            <tr key={event.seq}>
              <td>{event.seq}</td>
              <td>{formatIst(event.ts)}</td>
              <td>{event.actor}</td>
              <td>
                <code>{event.type}</code>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
