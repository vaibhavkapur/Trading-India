import type { AgentOutcome, Selections } from "../types";

interface Props {
  text: string;
  busy: boolean;
  supersedes: string | null;
  outcome: AgentOutcome | null;
  error: string | null;
  selections: Selections;
  onText: (value: string) => void;
  onSubmit: () => void;
  onChoose: (field: "instrument" | "product", value: string) => void;
  onCancelRevision: () => void;
}

const EXAMPLES = [
  "Buy 10 shares of MERUBANK",
  "Buy 10 NSE:MERUBANK CNC",
  "Sell 5 NILAINFO on NSE for delivery at 1634.50",
  "Invest 50000 rupees in NSE:MERUBANK for delivery",
  "Buy 100 NSE:MERUBANK CNC",
];

export function RequestPanel(props: Props) {
  const { outcome } = props;
  const clarification = outcome?.clarification ?? null;
  const selectable = clarification && (clarification.field === "instrument" || clarification.field === "product");

  return (
    <section className="card" aria-label="Request">
      <h2>What would you like to do?</h2>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          props.onSubmit();
        }}
      >
        <label htmlFor="request-text">Describe one order in plain words</label>
        <textarea
          id="request-text"
          rows={3}
          maxLength={1000}
          value={props.text}
          placeholder="Buy 10 shares of MERUBANK"
          onChange={(event) => props.onText(event.target.value)}
        />
        {props.supersedes && (
          <p className="notice">
            This will replace <code>{props.supersedes}</code>. Submitting retires that proposal and revokes any approval it has.{" "}
            <button type="button" className="link" onClick={props.onCancelRevision}>
              Keep it instead
            </button>
          </p>
        )}
        <div className="actions">
          <button type="submit" disabled={props.busy || props.text.trim() === ""}>
            {props.busy ? "Working…" : "Research and propose"}
          </button>
          <span className="muted">The agent can only read data and draft a proposal. It cannot approve or place anything.</span>
        </div>
      </form>

      <details>
        <summary>Examples</summary>
        <ul className="examples">
          {EXAMPLES.map((example) => (
            <li key={example}>
              <button type="button" className="link" onClick={() => props.onText(example)}>
                {example}
              </button>
            </li>
          ))}
        </ul>
      </details>

      {props.error && (
        <p className="alert" role="alert">
          {props.error}
        </p>
      )}

      {outcome && (
        <div className="outcome" aria-live="polite">
          <h3>
            <span className={`pill ${outcome.status.toLowerCase()}`}>{outcome.status.replaceAll("_", " ")}</span>
          </h3>
          {clarification ? (
            <>
              <p>{clarification.question}</p>
              {selectable && clarification.options.length > 0 ? (
                <ul className="options">
                  {clarification.options.map((option) => (
                    <li key={option.value}>
                      <button
                        type="button"
                        className="secondary"
                        disabled={props.busy}
                        onClick={() => props.onChoose(clarification.field as "instrument" | "product", option.value)}
                      >
                        {option.label}
                      </button>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="muted">Edit the request above to answer, then submit again.</p>
              )}
              <p className="muted">Nothing has been proposed. ({clarification.code})</p>
            </>
          ) : (
            <p>{outcome.summary}</p>
          )}
          {outcome.refusal && <p className="muted">Reason code: {outcome.refusal.code}</p>}
          {outcome.warnings.map((warning) => (
            <p key={warning} className="muted">
              {warning}
            </p>
          ))}
          <p className="muted">
            Reference <code>{outcome.correlation_id}</code>
          </p>
        </div>
      )}
    </section>
  );
}
