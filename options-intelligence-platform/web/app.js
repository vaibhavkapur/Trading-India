"use strict";
const { chain, payoffs } = JSON.parse(
  document.getElementById("data").textContent,
);
const el = (id) => document.getElementById(id);
const money = (x) =>
  x == null
    ? "—"
    : Number(x).toLocaleString("en-IN", { maximumFractionDigits: 3 });
const pct = (x) => (x == null ? "—" : (x * 100).toFixed(2) + "%");
const greek = (x) => (x == null ? "—" : x.toFixed(5));
const fmtDate = (x) =>
  new Date(x + "T12:00:00Z").toLocaleDateString("en-GB", {
    day: "2-digit",
    month: "short",
    year: "numeric",
    timeZone: "Asia/Kolkata",
  });
const fmtTime = (x) =>
  x
    ? new Date(x).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata" }) +
      " IST"
    : "Unknown";
const human = (s) => s.replaceAll("_", " ");
const side = (r) => (r.right === "C" ? "Call" : "Put");
const nameOf = (r) => money(r.strike_inr) + " " + side(r);
function node(tag, text, cls) {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
const dates = [...new Set(chain.rows.map((r) => r.expiry))];
const expiry = el("expiry");
dates.forEach((d) => {
  const o = node("option", fmtDate(d));
  o.value = d;
  expiry.append(o);
});
expiry.value = chain.term_structure[0]?.expiry ?? dates[0] ?? "";
el("asof").textContent =
  new Date(chain.as_of).toLocaleDateString("en-GB", {
    timeZone: "Asia/Kolkata",
    day: "numeric",
    month: "long",
    year: "numeric",
  }) +
  " · " +
  fmtTime(chain.as_of);
let tab = "market",
  selected = null;
const visible = () => chain.rows.filter((r) => r.expiry === expiry.value);
function overview(rows) {
  const term = chain.term_structure.find((t) => t.expiry === expiry.value);
  const metrics = [
    ["Index spot", "₹" + money(chain.spot_inr)],
    ["ATM model IV", pct(term?.atm_iv)],
    [
      "Priced contracts",
      rows.filter((r) => r.model.status === "ok").length + " / " + rows.length,
    ],
    [
      "Parity discrepancies",
      chain.parity.filter(
        (p) => p.expiry === expiry.value && p.status === "discrepancy",
      ).length,
    ],
  ];
  el("stats").replaceChildren(
    ...metrics.map(([label, val]) => {
      const dl = node("dl");
      dl.append(node("dt", label), node("dd", val));
      return dl;
    }),
  );
  el("term").replaceChildren(
    ...chain.term_structure.map((t) => {
      const line = node("div", null, "termrow");
      line.append(
        node("span", fmtDate(t.expiry)),
        node("strong", pct(t.atm_iv)),
      );
      return line;
    }),
  );
  const unit = chain.oi_unit === "contracts" ? "contracts" : "underlying units";
  const axis = node("div", null, "axis");
  ["Calls · " + unit, "Strike", "Puts · " + unit].forEach((t) =>
    axis.append(node("span", t)),
  );
  const chart = el("oi");
  chart.replaceChildren(axis);
  const maximum = Math.max(1, ...rows.map((r) => r.oi ?? 0));
  [...new Set(rows.map((r) => r.strike_inr))].forEach((k) => {
    const line = node("div", null, "oirow");
    ["C", "P"].forEach((right, i) => {
      if (i) line.append(node("span", money(k)));
      const oi = rows.find((r) => r.strike_inr === k && r.right === right)?.oi;
      const box = node("div");
      box.title = right + " " + money(oi);
      box.setAttribute("aria-label", box.title);
      if (oi != null) {
        const b = node("b", null, i ? "bar right" : "bar");
        b.style.width = (100 * oi) / maximum + "%";
        box.append(b);
      } else box.textContent = "—";
      line.append(box);
    });
    chart.append(line);
  });
}
const views = {
  market: [
    ["Bid ₹", (r) => money(r.bid_inr)],
    ["Ask ₹", (r) => money(r.ask_inr)],
    ["OI", (r) => money(r.oi)],
    ["Δ OI", (r) => money(r.oi_delta)],
    ["Model IV", (r) => pct(r.model.iv)],
    ["Model status", (r) => r.model.status],
  ],
  greeks: [
    ["IV", (r) => pct(r.model.iv)],
    ...["delta", "gamma", "vega", "theta", "rho"].map((k) => [
      k,
      (r) => greek(r.model[k]),
    ]),
    [
      "Vendor IV",
      (r) => (r.vendor.iv_pct == null ? "—" : money(r.vendor.iv_pct) + "%"),
    ],
  ],
  quality: [
    [
      "Quote age",
      (r) =>
        r.quality.age_seconds == null ? "—" : r.quality.age_seconds + " s",
    ],
    ["Quote flags", (r) => r.quality.flags.map(human).join(", ") || "Clear"],
    ["OI comparison", (r) => human(r.oi_status)],
    ["Parity", (r) => human(r.parity_status)],
  ],
};
function table(rows) {
  const head = node("tr");
  ["Contract", ...views[tab].map((v) => v[0])].forEach((t) =>
    head.append(node("th", t)),
  );
  el("columns").replaceChildren(head);
  el("rows").replaceChildren();
  rows.forEach((r) => {
    const tr = node("tr", null, selected === r ? "chosen" : null);
    const td = node("td"),
      pick = node("button", nameOf(r), "pick");
    pick.setAttribute("aria-pressed", String(selected === r));
    pick.onclick = () => {
      selected = r;
      render();
      document.querySelector(".chosen button")?.focus();
    };
    td.append(pick);
    tr.append(td);
    views[tab].forEach(([label, fn]) => {
      const cell = node("td");
      const val = fn(r);
      if (label === "Model status")
        cell.append(
          node("span", human(val), "status" + (val === "ok" ? "" : " issue")),
        );
      else cell.textContent = val;
      tr.append(cell);
    });
    el("rows").append(tr);
  });
}
function plot(points) {
  const ns = "http://www.w3.org/2000/svg";
  function svg(tag, attrs) {
    const e = document.createElementNS(ns, tag);
    Object.entries(attrs).forEach(([k, v]) => e.setAttribute(k, v));
    return e;
  }
  const x = points.map((p) => Number(p.settlement_inr)),
    y = points.map((p) => Number(p.pnl_inr));
  const lo = Math.min(...y, 0),
    hi = Math.max(...y, 0);
  const X = (v) => 18 + (440 * (v - x[0])) / (x[x.length - 1] - x[0] || 1);
  const Y = (v) => 10 + (96 * (hi - v)) / (hi - lo || 1);
  const s = svg("svg", {
    viewBox: "0 0 480 140",
    role: "img",
    "aria-label": "One-lot profit or loss in INR by expiry settlement",
  });
  s.append(
    svg("line", {
      x1: 18,
      x2: 458,
      y1: Y(0),
      y2: Y(0),
      stroke: "#a0b6ad",
      "stroke-dasharray": "4 4",
    }),
  );
  s.append(
    svg("polyline", {
      points: x.map((v, i) => X(v) + "," + Y(y[i])).join(" "),
      fill: "none",
      stroke: "#087e70",
      "stroke-width": 3,
    }),
  );
  [
    [18, "start", money(x[0])],
    [458, "end", money(x[x.length - 1])],
  ].forEach(([a, anchor, v]) => {
    const t = svg("text", { x: a, y: 130, "text-anchor": anchor });
    t.textContent = "₹" + v;
    s.append(t);
  });
  return s;
}
function details(r) {
  const target = el("payoff");
  target.replaceChildren();
  el("detail").replaceChildren();
  if (!r) {
    el("position").textContent = "No contracts at this expiry.";
    return;
  }
  const sample = payoffs[r.contract_id];
  el("position").textContent = nameOf(r) + " · " + fmtDate(r.expiry);
  if (sample) {
    const details = node("details");
    details.append(node("summary", "Settlement and P&L values"));
    const t = node("table"),
      head = node("tr");
    head.append(node("th", "Settlement ₹"), node("th", "P&L ₹"));
    t.append(head);
    sample.points.forEach((p) => {
      const tr = node("tr");
      tr.append(
        node("td", money(p.settlement_inr)),
        node("td", money(p.pnl_inr)),
      );
      t.append(tr);
    });
    details.append(t);
    target.append(plot(sample.points), details);
  } else
    target.append(
      node("p", "Payoff unavailable · " + human(r.model.status), "note"),
    );
  const fields = [
    ["Model status", human(r.model.status)],
    ["Lot size", r.lot + " units"],
    ["Lot rule effective", fmtDate(r.lot_effective_from)],
    ["Reference premium", r.mid_inr == null ? "—" : "₹" + money(r.mid_inr)],
    [
      "Observed / ingested",
      fmtTime(r.observed_at) + " / " + fmtTime(r.ingested_at),
    ],
    ["OI comparison", human(r.oi_status)],
    ["Put-call parity", human(r.parity_status)],
    ...Object.entries(r.vendor).map(([k, v]) => [
      "Vendor " + human(k),
      v ?? "—",
    ]),
  ];
  fields.forEach(([k, v]) => el("detail").append(node("dt", k), node("dd", v)));
}
function render() {
  const rows = visible();
  if (!rows.includes(selected)) {
    const atm = chain.term_structure.find(
      (t) => t.expiry === expiry.value,
    )?.atm_strike_inr;
    selected =
      rows.find((r) => r.strike_inr === atm && r.right === "C") ?? rows[0];
  }
  overview(rows);
  table(rows);
  details(selected);
}
document.querySelectorAll("[data-tab]").forEach(
  (b) =>
    (b.onclick = () => {
      tab = b.dataset.tab;
      document
        .querySelectorAll("[data-tab]")
        .forEach((p) => p.setAttribute("aria-pressed", String(p === b)));
      table(visible());
    }),
);
el("alert-title").textContent =
  "Quality alerts · all expiries (" + chain.alerts.length + ")";
chain.alerts.forEach((a) => {
  const item = node("li"),
    r = chain.rows.find((r) => r.contract_id === a.contracts[0]);
  const link = node(
    "button",
    fmtDate(r.expiry) +
      " · " +
      money(r.strike_inr) +
      " · " +
      (a.contracts.length === 2 ? "Call / Put" : side(r)),
    "pick",
  );
  link.onclick = () => {
    expiry.value = r.expiry;
    selected = r;
    render();
    document.querySelector(".chosen button")?.focus();
  };
  item.append(node("span", human(a.code) + " "), link);
  el("alert-list").append(item);
});
expiry.onchange = render;
render();
