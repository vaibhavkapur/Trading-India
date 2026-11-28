(function () {
  "use strict";
  const e = React.createElement;
  const { useState, useEffect, useCallback } = React;

  function badgeClass(val) {
    const v = String(val || "").toLowerCase();
    if (v.includes("high") || v.includes("critical") || v.includes("overdue")) return "badge badge-high";
    if (v.includes("low") || v.includes("settled") || v.includes("closed") || v.includes("explained")) return "badge badge-low";
    if (v.includes("medium") || v.includes("pending") || v.includes("open")) return "badge badge-medium";
    return "badge badge-info";
  }

  function App() {
    const [tab, setTab] = useState("breaks");
    const [health, setHealth] = useState(null);
    const [breaks, setBreaks] = useState([]);
    const [obligations, setObligations] = useState([]);
    const [balances, setBalances] = useState([]);
    const [sources, setSources] = useState([]);
    const [asOfDate, setAsOfDate] = useState("2026-11-26");
    const [message, setMessage] = useState(null);
    const [error, setError] = useState(null);
    const [reviewForms, setReviewForms] = useState({});

    const loadAll = useCallback(async () => {
      try {
        const [h, br, ob, ba, src] = await Promise.all([
          fetch("/healthz").then((r) => r.json()),
          fetch("/api/v1/breaks").then((r) => r.json()),
          fetch("/api/v1/obligations").then((r) => r.json()),
          fetch("/api/v1/balances").then((r) => r.json()),
          fetch("/api/v1/sources").then((r) => r.json()),
        ]);
        setHealth(h);
        setBreaks(br.breaks || []);
        setObligations(ob.obligations || []);
        setBalances(ba.balances || []);
        setSources(src.sources || []);
        if (br.as_of_date) setAsOfDate(br.as_of_date);
      } catch (err) {
        setError("Failed loading reconciliation state: " + err.message);
      }
    }, []);

    useEffect(() => {
      loadAll();
    }, [loadAll]);

    const runReconciliation = async () => {
      setError(null);
      setMessage(null);
      const resp = await fetch("/api/v1/runs/execute", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ as_of_date: asOfDate }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setError(data.message || "Reconciliation run failed");
        return;
      }
      setMessage("Reconciliation run " + data.run_id + " completed (" + data.total_breaks + " breaks).");
      loadAll();
    };

    const submitEvidence = async (breakID) => {
      setError(null);
      setMessage(null);
      const form = reviewForms[breakID] || { reviewer: "ops-reviewer", action: "EXPLAIN", note: "" };
      const resp = await fetch("/api/v1/breaks/" + encodeURIComponent(breakID) + "/evidence", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(form),
      });
      const data = await resp.json();
      if (!resp.ok) {
        setError((data.code ? "[" + data.code + "] " : "") + (data.message || "Evidence failed"));
        return;
      }
      setMessage("Appended immutable evidence seq #" + data.evidence.sequence_no + " (" + data.status + ").");
      setReviewForms((prev) => ({ ...prev, [breakID]: { ...form, note: "" } }));
      loadAll();
    };

    const updateForm = (breakID, patch) => {
      setReviewForms((prev) => ({
        ...prev,
        [breakID]: Object.assign({ reviewer: "ops-reviewer", action: "EXPLAIN", note: "" }, prev[breakID], patch),
      }));
    };

    return e("div", { className: "container" },
      e("header", null,
        e("div", null,
          e("h1", null, "Indian Trade Settlement & Reconciliation Engine"),
          e("div", { className: "subtitle" },
            health
              ? "Mode: " + health.execution_mode + " | Calendar: " + health.calendar_version + " | As-Of (IST): " + asOfDate + " | Read-Only Audit Engine"
              : "Loading service status..."
          )
        ),
        e("div", { className: "actions" },
          e("input", {
            type: "text",
            value: asOfDate,
            onChange: (ev) => setAsOfDate(ev.target.value),
            style: { background: "#171e26", color: "#e6edf3", border: "1px solid #283340", borderRadius: "6px", padding: "6px 8px", width: "120px" },
            title: "As-Of Date (YYYY-MM-DD IST)"
          }),
          e("button", { className: "primary", onClick: runReconciliation }, "Re-run Reconciliation"),
          e("a", { className: "btn", href: "/api/v1/export?format=json", target: "_blank" }, "Export Audit JSON"),
          e("a", { className: "btn", href: "/api/v1/export?format=csv", target: "_blank" }, "Export Breaks CSV")
        )
      ),

      error && e("div", { className: "notice err" }, error),
      message && e("div", { className: "notice ok" }, message),

      e("div", { className: "grid" },
        e("div", { className: "card" },
          e("div", { className: "card-label" }, "Open / Total Breaks"),
          e("div", { className: "card-value" },
            breaks.filter((b) => b.status !== "CLOSED_WITH_EVIDENCE").length + " / " + breaks.length
          )
        ),
        e("div", { className: "card" },
          e("div", { className: "card-label" }, "Settled Cash (INR)"),
          e("div", { className: "card-value" }, balances[0] ? balances[0].settled_cash_balance : "0.0000")
        ),
        e("div", { className: "card" },
          e("div", { className: "card-label" }, "Pending Pay-In (INR)"),
          e("div", { className: "card-value" }, balances[0] ? balances[0].pending_pay_in : "0.0000")
        ),
        e("div", { className: "card" },
          e("div", { className: "card-label" }, "Projected Net Cash (INR)"),
          e("div", { className: "card-value" }, balances[0] ? balances[0].net_projected_balance : "0.0000")
        ),
        e("div", { className: "card" },
          e("div", { className: "card-label" }, "Ingested Source Hashes"),
          e("div", { className: "card-value" }, sources.length)
        )
      ),

      e("div", { className: "tabs" },
        ["breaks", "obligations", "balances", "sources"].map((t) =>
          e("button", {
            key: t,
            className: "tab" + (tab === t ? " active" : ""),
            onClick: () => setTab(t),
          }, t.toUpperCase())
        )
      ),

      tab === "breaks" && e("table", null,
        e("thead", null, e("tr", null,
          e("th", null, "Break / Category"),
          e("th", null, "Instrument / Date"),
          e("th", null, "Expected vs Observed"),
          e("th", null, "Status & Immutable Evidence")
        )),
        e("tbody", null, breaks.map((b) => {
          const form = reviewForms[b.break_id] || { reviewer: "ops-reviewer", action: "EXPLAIN", note: "" };
          return e("tr", { key: b.break_id },
            e("td", null,
              e("div", { className: "mono" }, b.break_id),
              e("div", { style: { marginTop: "4px" } },
                e("span", { className: badgeClass(b.severity) }, b.severity), " ",
                e("span", { className: "badge badge-info" }, b.category)
              )
            ),
            e("td", null,
              e("div", null, (b.broker || "") + " " + (b.exchange || "") + " " + (b.segment || "")),
              e("div", { className: "mono" }, (b.symbol || "-") + " (" + (b.trade_date || "-") + ")"),
              e("div", { className: "subtitle" }, b.summary)
            ),
            e("td", { className: "mono" },
              e("div", null, "Exp: " + (b.expected_value === null ? "UNKNOWN" : b.expected_value)),
              e("div", null, "Obs: " + (b.observed_value === null ? "UNKNOWN" : b.observed_value)),
              e("div", null, "Var: " + (b.variance === null ? "UNKNOWN" : b.variance)),
              b.expected_quantity !== undefined && e("div", null, "Qty: " + b.expected_quantity + " vs " + b.observed_quantity)
            ),
            e("td", null,
              e("span", { className: badgeClass(b.status) }, b.status),
              e("div", { className: "evidence-box" },
                (b.evidence || []).length === 0
                  ? e("div", { className: "subtitle" }, "No review evidence recorded yet.")
                  : (b.evidence || []).map((ev) =>
                      e("div", { key: ev.evidence_id, className: "evidence-item" },
                        e("div", null, "#" + ev.sequence_no + " [" + ev.action + "] by " + ev.reviewer),
                        e("div", null, ev.note),
                        e("div", { className: "mono subtitle" }, "hash: " + ev.entry_hash.slice(0, 20) + "...")
                      )
                    ),
                b.status !== "CLOSED_WITH_EVIDENCE" && e("div", { className: "review-form" },
                  e("select", {
                    value: form.action,
                    onChange: (ev) => updateForm(b.break_id, { action: ev.target.value })
                  },
                    ["START_REVIEW", "COMMENT", "CLASSIFY_ROUNDING", "EXPLAIN", "ESCALATE", "CLOSE"].map((a) =>
                      e("option", { key: a, value: a }, a)
                    )
                  ),
                  e("input", {
                    type: "text",
                    placeholder: "Immutable audit note...",
                    value: form.note,
                    onChange: (ev) => updateForm(b.break_id, { note: ev.target.value })
                  }),
                  e("button", { onClick: () => submitEvidence(b.break_id) }, "Append")
                )
              )
            )
          );
        }))
      ),

      tab === "obligations" && e("table", null,
        e("thead", null, e("tr", null,
          e("th", null, "Instrument & Segment"),
          e("th", null, "Trade -> Due Date"),
          e("th", null, "Holiday Shifts"),
          e("th", null, "Net Qty / Funds (INR)"),
          e("th", null, "Status")
        )),
        e("tbody", null, obligations.map((ob) =>
          e("tr", { key: ob.obligation_id },
            e("td", null,
              e("div", null, ob.symbol + " (" + ob.exchange + " " + ob.segment + ")"),
              e("div", { className: "mono subtitle" }, ob.settlement_cycle + " | " + ob.calendar_version)
            ),
            e("td", { className: "mono" }, ob.trade_date + " -> " + ob.due_date),
            e("td", null,
              (ob.holiday_shifts || []).length === 0
                ? e("span", { className: "subtitle" }, "None")
                : (ob.holiday_shifts || []).map((s, idx) =>
                    e("div", { key: idx, className: "mono" }, s.skipped_date + ": " + s.reason)
                  )
            ),
            e("td", { className: "mono" },
              e("div", null, "Net Qty: " + ob.net_quantity + " " + ob.instrument_unit),
              e("div", null, "Funds: " + ob.funds_obligation + " INR"),
              e("div", { className: "subtitle" }, "Pending: " + ob.pending_amount + " INR")
            ),
            e("td", null, e("span", { className: badgeClass(ob.status) }, ob.status))
          )
        ))
      ),

      tab === "balances" && e("table", null,
        e("thead", null, e("tr", null,
          e("th", null, "Broker"),
          e("th", null, "As-Of Date"),
          e("th", null, "Settled Cash (INR)"),
          e("th", null, "Pending Pay-In (INR)"),
          e("th", null, "Pending Pay-Out (INR)"),
          e("th", null, "Projected Net (INR)")
        )),
        e("tbody", null, balances.map((b) =>
          e("tr", { key: b.broker },
            e("td", null, b.broker),
            e("td", { className: "mono" }, b.as_of_date),
            e("td", { className: "mono" }, b.settled_cash_balance),
            e("td", { className: "mono" }, b.pending_pay_in),
            e("td", { className: "mono" }, b.pending_pay_out),
            e("td", { className: "mono" }, b.net_projected_balance)
          )
        ))
      ),

      tab === "sources" && e("table", null,
        e("thead", null, e("tr", null,
          e("th", null, "Source Type"),
          e("th", null, "File"),
          e("th", null, "Records"),
          e("th", null, "Content SHA-256"),
          e("th", null, "First Ingested (UTC)")
        )),
        e("tbody", null, sources.map((s) =>
          e("tr", { key: s.source_id },
            e("td", null, s.source_type),
            e("td", null, s.file_name),
            e("td", { className: "mono" }, s.record_count),
            e("td", { className: "mono" }, s.content_sha256),
            e("td", { className: "mono" }, s.first_ingested_time_utc)
          )
        ))
      )
    );
  }

  ReactDOM.render(e(App), document.getElementById("root"));
})();
