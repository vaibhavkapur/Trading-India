(() => {
  let state = null;
  let selectedAccount = null;

  const fmtINR = (paise) => {
    if (paise === null || paise === undefined) return "N/A (unknown)";
    const sign = paise < 0 ? "-" : "";
    const abs = Math.abs(paise);
    const rupees = Math.floor(abs / 100).toLocaleString("en-IN");
    const dec = String(abs % 100).padStart(2, "0");
    return `${sign}₹${rupees}.${dec}`;
  };

  const escapeHTML = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;" }[c]));

  async function refreshState() {
    const res = await fetch("/api/state");
    if (!res.ok) return;
    state = await res.json();
    render();
  }

  function render() {
    if (!state) return;
    document.getElementById("mode-pill").textContent = `MODE: ${state.mode}`;
    const guard = state.credential_guard || {};
    const guardPill = document.getElementById("guard-pill");
    guardPill.textContent = guard.passed ? "LIVE CREDENTIALS: ISOLATED" : "CREDENTIAL VIOLATION";
    guardPill.className = `badge ${guard.passed ? "badge-ok" : "badge-err"}`;

    const sess = state.session || {};
    const sessPill = document.getElementById("session-pill");
    sessPill.textContent = `IST ${sess.phase || "--"} (${(sess.timestamp_ist || "").slice(11, 19)})`;
    sessPill.className = `badge ${sess.can_match ? "badge-ok" : "badge-warn"}`;

    document.getElementById("ledger-hash").textContent = (state.combined_ledger_hash || "--").slice(0, 24) + "...";

    const acctSelect = document.getElementById("account-select");
    const accounts = state.accounts || [];
    if (!selectedAccount && accounts.length > 0) {
      selectedAccount = accounts[0].id;
    }
    acctSelect.innerHTML = accounts.map((a) => `<option value="${escapeHTML(a.id)}" ${a.id === selectedAccount ? "selected" : ""}>${escapeHTML(a.id)} — ${escapeHTML(a.name)}</option>`).join("");

    const instSelect = document.getElementById("ord-instrument");
    const prevInst = instSelect.value;
    instSelect.innerHTML = (state.instruments || []).map((i) => `<option value="${escapeHTML(i.id)}">${escapeHTML(i.id)} (lot ${i.lot_size}, tick ₹${(i.tick_size_paise / 100).toFixed(2)})</option>`).join("");
    if (prevInst) instSelect.value = prevInst;

    const acct = accounts.find((a) => a.id === selectedAccount) || accounts[0];
    renderKPIs(acct);
    renderQuotes();
    renderPositions(acct);
    renderOrders(acct);
    renderFills(acct);
    renderLedger(acct);
  }

  function renderKPIs(acct) {
    const grid = document.getElementById("kpi-grid");
    if (!acct) { grid.innerHTML = ""; return; }
    const kpis = [
      { label: "Available Cash", val: fmtINR(acct.cash_paise) },
      { label: "Reserved Cash", val: fmtINR(acct.reserved_cash_paise) },
      { label: "Buying Power", val: fmtINR(acct.buying_power_paise) },
      { label: "Realized P&L", val: fmtINR(acct.realized_pnl_paise), cls: acct.realized_pnl_paise >= 0 ? "pos" : "neg" },
      { label: "Unrealized P&L", val: fmtINR(acct.unrealized_pnl_paise), cls: (acct.unrealized_pnl_paise || 0) >= 0 ? "pos" : "neg" },
      { label: "Total Charges", val: fmtINR(acct.total_charges_paise) },
      { label: "Total Equity", val: fmtINR(acct.equity_paise) },
    ];
    grid.innerHTML = kpis.map((k) => `<div class="kpi"><div class="kpi-label">${escapeHTML(k.label)}</div><div class="kpi-val ${k.cls || ""}">${escapeHTML(k.val)}</div></div>`).join("");
  }

  function renderQuotes() {
    const wrap = document.getElementById("quotes-table-wrap");
    const fresh = (state.metrics && state.metrics.feed_freshness) || {};
    const quotes = state.quotes || {};
    const keys = Array.from(new Set([...Object.keys(fresh), ...Object.keys(quotes)])).sort();
    if (keys.length === 0) {
      wrap.innerHTML = "<p>No quotes ingested yet.</p>";
      return;
    }
    const rows = keys.map((k) => {
      const f = fresh[k] || {};
      const q = quotes[k] || {};
      const status = f.stale ? `<span class="badge badge-warn">STALE (PAUSED)</span>` : `<span class="badge badge-ok">FRESH</span>`;
      return `<tr>
        <td class="mono">${escapeHTML(k)}</td>
        <td>${fmtINR(q.bid_paise)} (${q.bid_size ?? "-"})</td>
        <td>${fmtINR(q.ask_paise)} (${q.ask_size ?? "-"})</td>
        <td>${fmtINR(q.last_paise)}</td>
        <td>${status}</td>
      </tr>`;
    }).join("");
    wrap.innerHTML = `<table><thead><tr><th>Instrument</th><th>Bid (Sz)</th><th>Ask (Sz)</th><th>Last</th><th>Stale Guard</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  function renderPositions(acct) {
    const wrap = document.getElementById("positions-wrap");
    const list = (acct && state.positions && state.positions[acct.id]) || [];
    if (list.length === 0) { wrap.innerHTML = "<p>No positions.</p>"; return; }
    const rows = list.map((p) => `<tr>
      <td class="mono">${escapeHTML(p.instrument_id)}</td>
      <td>${p.quantity}</td>
      <td>${fmtINR(p.avg_cost_paise)}</td>
      <td>${fmtINR(p.market_price_paise)}</td>
      <td>${fmtINR(p.market_value_paise)}</td>
      <td class="${(p.unrealized_pnl_paise || 0) >= 0 ? "pos" : "neg"}">${fmtINR(p.unrealized_pnl_paise)}</td>
      <td class="${p.realized_pnl_paise >= 0 ? "pos" : "neg"}">${fmtINR(p.realized_pnl_paise)}</td>
    </tr>`).join("");
    wrap.innerHTML = `<table><thead><tr><th>Instrument</th><th>Qty</th><th>Avg Cost</th><th>Mark Price</th><th>Market Value</th><th>Unrealized P&L</th><th>Realized P&L</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  function renderOrders(acct) {
    const wrap = document.getElementById("orders-wrap");
    const list = (state.orders || []).filter((o) => !acct || o.account_id === acct.id);
    if (list.length === 0) { wrap.innerHTML = "<p>No orders.</p>"; return; }
    const rows = list.map((o) => {
      const canCancel = o.status === "ACCEPTED" || o.status === "PARTIALLY_FILLED";
      return `<tr>
        <td class="mono">${escapeHTML(o.id)}</td>
        <td class="mono">${escapeHTML(o.instrument_id)}</td>
        <td>${escapeHTML(o.side)} ${escapeHTML(o.order_type)} (${escapeHTML(o.product)})</td>
        <td>${o.filled_qty} / ${o.quantity}</td>
        <td>${o.limit_price_paise ? fmtINR(o.limit_price_paise) : "MKT"}</td>
        <td>${escapeHTML(o.status)} ${o.reject_code ? `(${escapeHTML(o.reject_code)})` : ""}</td>
        <td>${canCancel ? `<button class="btn btn-sm" data-cancel="${escapeHTML(o.id)}">Cancel</button>` : "-"}</td>
      </tr>`;
    }).join("");
    wrap.innerHTML = `<table><thead><tr><th>Order ID</th><th>Instrument</th><th>Details</th><th>Filled / Qty</th><th>Price</th><th>Status</th><th>Action</th></tr></thead><tbody>${rows}</tbody></table>`;
    wrap.querySelectorAll("[data-cancel]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await fetch(`/api/orders/${encodeURIComponent(btn.dataset.cancel)}/cancel`, { method: "POST" });
        await refreshState();
      });
    });
  }

  function renderFills(acct) {
    const wrap = document.getElementById("fills-wrap");
    const list = (state.fills || []).filter((f) => !acct || f.account_id === acct.id);
    if (list.length === 0) { wrap.innerHTML = "<p>No fills yet.</p>"; return; }
    const rows = list.map((f) => `<tr>
      <td class="mono">${escapeHTML(f.id)}</td>
      <td class="mono">${escapeHTML(f.order_id)}</td>
      <td>${escapeHTML(f.side)} ${f.quantity} @ ${fmtINR(f.price_paise)} ${f.partial ? "(PARTIAL)" : ""}</td>
      <td>${fmtINR(f.gross_value_paise)}</td>
      <td>Brok ${fmtINR(f.charges.brokerage_paise)} | STT ${fmtINR(f.charges.stt_paise)} | Exch ${fmtINR(f.charges.exchange_txn_paise)} | Stamp ${fmtINR(f.charges.stamp_duty_paise)} | GST ${fmtINR(f.charges.gst_paise)}</td>
      <td>${fmtINR(f.charges.total_paise)}</td>
      <td class="mono">${escapeHTML(f.quote_id)}</td>
    </tr>`).join("");
    wrap.innerHTML = `<table><thead><tr><th>Fill ID</th><th>Order</th><th>Execution</th><th>Gross</th><th>Itemized Charges</th><th>Total Charges</th><th>Quote</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  function renderLedger(acct) {
    const wrap = document.getElementById("ledger-wrap");
    const list = (acct && state.ledger_entries && state.ledger_entries[acct.id]) || [];
    if (list.length === 0) { wrap.innerHTML = "<p>No ledger entries.</p>"; return; }
    const rows = list.map((e) => `<tr>
      <td>#${e.sequence}</td>
      <td>${escapeHTML(e.entry_type)}</td>
      <td class="mono">${escapeHTML(e.ref_id)}</td>
      <td>${fmtINR(e.cash_delta_paise)}</td>
      <td>${e.position_qty_delta}</td>
      <td class="mono">${e.postings.map((p) => `${p.account}: ${fmtINR(p.amount_paise)}`).join(" | ")}</td>
      <td class="mono">${escapeHTML(e.entry_hash.slice(0, 14))}...</td>
    </tr>`).join("");
    wrap.innerHTML = `<table><thead><tr><th>Seq</th><th>Type</th><th>Ref</th><th>Cash Delta</th><th>Pos Delta</th><th>Double-Entry Postings (Sum=0)</th><th>SHA-256</th></tr></thead><tbody>${rows}</tbody></table>`;
  }

  document.getElementById("account-select").addEventListener("change", (e) => {
    selectedAccount = e.target.value;
    render();
  });

  document.getElementById("order-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fb = document.getElementById("order-feedback");
    const orderType = document.getElementById("ord-type").value;
    const priceINR = parseFloat(document.getElementById("ord-price").value);
    const payload = {
      client_order_id: `WEB-${Date.now()}`,
      account_id: selectedAccount,
      instrument_id: document.getElementById("ord-instrument").value,
      side: document.getElementById("ord-side").value,
      order_type: orderType,
      product: document.getElementById("ord-product").value,
      quantity: parseInt(document.getElementById("ord-qty").value, 10),
    };
    if (orderType === "LIMIT") {
      payload.limit_price_paise = Math.round(priceINR * 100);
    }
    const res = await fetch("/api/orders", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      fb.textContent = `Rejected: ${(data.error && data.error.message) || "order error"}`;
      fb.className = "feedback neg";
    } else {
      fb.textContent = `Accepted ${data.order.id} (${data.order.status})`;
      fb.className = "feedback pos";
    }
    await refreshState();
  });

  document.getElementById("btn-replay").addEventListener("click", async () => {
    await fetch("/api/replay", { method: "POST" });
    await refreshState();
  });

  document.getElementById("btn-fresh-tick").addEventListener("click", async () => {
    const instr = document.getElementById("ord-instrument").value || "NSE:CASH:SYNTH_ALPHA";
    const cur = (state && state.quotes && state.quotes[instr]) || { bid_paise: 254000, ask_paise: 254050 };
    const bid = (cur.bid_paise || 254000) + 100;
    const ask = (cur.ask_paise || 254050) + 100;
    await fetch("/api/quotes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        quote: {
          id: `WEB-Q-${Date.now()}`,
          source: "dashboard_sim",
          instrument_id: instr,
          effective_date: "2026-11-27",
          bid_paise: bid,
          ask_paise: ask,
          last_paise: bid,
          bid_size: 200,
          ask_size: 200,
        },
      }),
    });
    await refreshState();
  });

  document.getElementById("btn-stale-tick").addEventListener("click", async () => {
    const instr = document.getElementById("ord-instrument").value || "NSE:CASH:SYNTH_ALPHA";
    const now = new Date("2026-11-27T03:46:00Z");
    const staleObs = new Date(now.getTime() - 12000);
    await fetch("/api/quotes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        clock_utc: now.toISOString(),
        quote: {
          id: `WEB-STALE-${Date.now()}`,
          source: "dashboard_sim",
          instrument_id: instr,
          effective_date: "2026-11-27",
          observed_at_utc: staleObs.toISOString(),
          ingested_at_utc: now.toISOString(),
          bid_paise: 250000,
          ask_paise: 250050,
          last_paise: 250000,
          bid_size: 200,
          ask_size: 200,
        },
      }),
    });
    await refreshState();
  });

  function connectWS() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const wsPill = document.getElementById("ws-pill");
    const ws = new WebSocket(`${proto}://${location.host}/ws`);
    ws.onopen = () => {
      wsPill.textContent = "WS: live";
      wsPill.className = "badge badge-ok";
    };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "STATE_SNAPSHOT") {
        state = msg.payload;
        render();
      } else {
        refreshState();
      }
    };
    ws.onclose = () => {
      wsPill.textContent = "WS: reconnecting";
      wsPill.className = "badge badge-warn";
      setTimeout(connectWS, 1500);
    };
  }

  refreshState();
  connectWS();
})();
