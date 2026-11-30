// Browser tests of the workstation against the real fixture stack (make ui-e2e).
//
// Drives the installed Chrome through playwright-core; no browser is downloaded. The stack must already be up on a
// freshly reset fixture (scripts/ui_e2e.py does that). Tests run in order and share one page, like one user session:
// the scenario clock only moves when a test advances it.
//
// With IATP_UI_FRAMES set, key screens are saved there as PNG frames for the demo walkthrough.
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const BASE = process.env.IATP_BFF_URL || "http://127.0.0.1:8080";
const FRAMES = process.env.IATP_UI_FRAMES || "";
const NSE = "fixture:NSE:CASH:EQ:FIXCO";
const loginCode = () => {
  const line = fs.readFileSync(path.join(ROOT, ".run", "secrets.env"), "utf8").split("\n").find((l) => l.startsWith("IATP_DEV_LOGIN_CODE="));
  if (!line) throw new Error("no dev login code; start the stack first");
  return line.split("=")[1].trim();
};

let browser, page, frame = 0;
const consoleErrors = [];

const tab = (name) => page.getByRole("navigation", { name: "Views" }).getByRole("button", { name, exact: true });
const go = async (name) => { await tab(name).click(); await page.locator(`nav.tabs button[aria-current="page"]`, { hasText: name }).waitFor(); };
const see = (locator, timeout = 15000) => locator.first().waitFor({ state: "visible", timeout });
const panel = (id) => page.locator(`section[aria-labelledby="${id}"]`);
const text = (s) => page.getByText(s, { exact: false });
// The event stream keeps a connection open, so "network idle" never comes; a short pause lets a render finish.
const settle = () => page.waitForTimeout(500);
const shot = async (name) => {
  if (!FRAMES) return;
  await settle();
  await page.evaluate(() => window.scrollTo(0, 0));
  frame += 1;
  await page.screenshot({ path: path.join(FRAMES, `${String(frame).padStart(2, "0")}-${name}.png`) });
};
// Reads through the BFF with the page's own session. The BFF rate-limits each session; a 429 is waited out, not treated as data.
const api = async (p) => {
  for (let i = 0; ; i += 1) {
    const r = await page.evaluate(async (u) => { const x = await fetch("/api/v1" + u, { credentials: "same-origin" }); return { status: x.status, body: await x.json() }; }, p);
    if (r.status !== 429 || i >= 8) return r.body;
    await new Promise((res) => setTimeout(res, 1000));
  }
};
const until = async (what, fn, timeout = 20000) => {
  const deadline = Date.now() + timeout;
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() > deadline) throw new Error("timed out waiting for " + what);
    await new Promise((r) => setTimeout(r, 300));
  }
};
const signIn = async (user) => {
  await page.goto(BASE);
  await see(page.getByLabel("Fixture user"));
  await page.getByLabel("Fixture user").selectOption(user);
  await page.getByLabel(/Login code/).fill(loginCode());
  await page.getByRole("button", { name: "Sign in" }).click();
  await see(page.getByRole("navigation", { name: "Views" }));
};
const advance = async (label) => {
  await go("Overview");
  const before = (await api("/status")).market_cursor;
  await page.getByRole("button", { name: label }).click();
  await until("the scenario clock to advance", async () => (await api("/status")).market_cursor > before);
};
const fillTicket = async ({ qty, limit, symbol = "FIXCO" }) => {
  await go("Approval ticket");
  await page.getByLabel("Symbol or listing").fill(symbol);
  await page.getByLabel("Quantity (units)").fill(String(qty));
  await page.getByLabel("Limit price (₹)").fill(limit);
  await page.getByRole("button", { name: "Preview", exact: true }).click();
  if (symbol !== "FIXCO") return;
  // FIXCO is listed on two venues: the ticket must ask rather than pick one.
  const choices = page.getByRole("group", { name: "Choose a listing" });
  await see(choices);
  await choices.getByRole("button", { name: /NSE/ }).click();
  await page.getByRole("button", { name: "Preview", exact: true }).click();
};
const rupees = (paise) => (paise / 100).toFixed(2);
const zerodhaQuote = async () => (await api("/quotes?listing_id=" + NSE)).snapshots[0].quotes.find((q) => q.source.broker === "zerodha");

before(async () => {
  if (FRAMES) fs.mkdirSync(FRAMES, { recursive: true });
  browser = await chromium.launch({ channel: "chrome", headless: true });
  const context = await browser.newContext({ viewport: { width: 1180, height: 760 }, deviceScaleFactor: 1 });
  page = await context.newPage();
  page.setDefaultTimeout(15000);
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("pageerror", (e) => consoleErrors.push(String(e)));
});

after(async () => { await browser?.close(); });

test("sign-in gate: a wrong code is refused, the right one opens a clearly labelled fixture session", async () => {
  await page.goto(BASE);
  await see(page.getByRole("heading", { name: "Indian Agentic Trading Platform" }));
  await see(text("no live order can be placed"));
  await page.getByLabel(/Login code/).fill("not-the-code");
  await page.getByRole("button", { name: "Sign in" }).click();
  await see(page.locator(".banner.error, [role=alert]"));
  assert.equal(await page.getByRole("navigation", { name: "Views" }).count(), 0, "signed in with a wrong code");
  await signIn("usr_demo");
  const bar = page.getByRole("status", { name: "Session status" });
  await see(bar.getByText("FIXTURE · synthetic"));
  await see(bar.getByText("no live execution"));
  assert.equal(await page.getByLabel(/Login code/).count(), 0);
});

test("overview: integration status from evidence, virtual accounts, and a clock that moves only on request", async () => {
  await see(text("Components integrated"));
  await see(text("30 / 30"));
  await see(panel("ov-health").locator("table tbody tr").nth(29));
  const c0 = (await api("/status")).market_cursor;
  await new Promise((r) => setTimeout(r, 1200));
  assert.equal((await api("/status")).market_cursor, c0, "the scenario clock moved on its own");
  await advance("Replay 100 market events");
  assert.equal((await api("/status")).market_cursor, c0 + 100);
  await see(panel("ov-paper").locator("table tbody tr"));
  await shot("overview");
});

test("market watch and portfolio: quotes per source, broker snapshot and consolidated risk with disclosed coverage", async () => {
  await go("Market watch");
  await see(panel("mw").locator("table tbody tr"));
  await see(panel("mw").getByText("zerodha"));
  await shot("market-watch");
  await go("Portfolio");
  await see(panel("pf-broker"));
  await page.getByRole("button", { name: "Run consolidated risk" }).click();
  await see(panel("pf-risk"));
  await shot("portfolio-risk");
});

test("agent workspace: a research-and-trade request yields cited evidence and a typed draft, never an order", async () => {
  await go("Agent workspace");
  await page.getByRole("button", { name: "Send" }).click();
  await see(panel("ag-chat").locator(".preview-box"));
  const options = page.getByRole("group", { name: "Clarification options" }).getByRole("button");
  if (await options.count()) {
    await shot("agent-clarification");
    await options.filter({ hasText: "NSE" }).first().click();
  }
  await see(text("Typed draft"));
  await see(panel("ag-ev").getByText("company brief", { exact: false }));
  await see(text("The agent has 0 write tools"));
  assert.equal((await api("/orders")).orders.length, 0, "the agent created an order");
  assert.equal((await api("/proposals")).proposals.length, 0, "the agent created a proposal");
  await shot("agent-draft-with-evidence");
  await page.getByRole("button", { name: "Open in approval ticket" }).click();
  await see(panel("tk-form"));
});

test("approval ticket: preview shows the exact terms and checks; approve and submit are separate, explicit steps", async () => {
  await advance("Replay 100 market events");
  const q = await zerodhaQuote();
  await fillTicket({ qty: 60, limit: rupees(q.ask_paise + 100) });
  await see(text("Approval ticket — AWAITING APPROVAL"));
  await see(panel("tk-ticket").locator("code", { hasText: "sha256:" }));
  await see(panel("tk-ticket").locator(".checks-list li.ok"));
  assert.equal((await api("/orders")).orders.length, 0, "a preview created an order");
  await shot("ticket-preview");
  await page.getByRole("button", { name: "Approve these exact terms" }).click();
  await see(text("Approval ticket — APPROVED"));
  assert.equal((await api("/orders")).orders.length, 0, "an approval created an order");
  await shot("ticket-approved");
  await page.getByRole("button", { name: "Submit simulated order" }).click();
  await see(panel("or-blotter").locator("table tbody tr"));
  assert.equal((await api("/orders")).orders.length, 1);
});

test("orders: the simulated order fills as the clock advances, every fill is shown, and the ledger stays balanced", async () => {
  // Dispatch is asynchronous (outbox). Wait until the matcher holds the order before moving the clock, or the
  // scenario stream is spent on quotes the order could never have seen.
  await until("the order to be dispatched", async () => ["SUBMITTED", "PARTIALLY_FILLED", "FILLED"].includes((await api("/orders")).orders[0].state));
  for (let i = 0; i < 8; i += 1) {
    const o = (await api("/orders")).orders[0];
    if (o.state === "FILLED") break;
    await advance("Advance 5 s");
  }
  const o = (await api("/orders")).orders[0];
  assert.equal(o.state, "FILLED");
  await go("Orders and fills");
  await panel("or-blotter").locator("table tbody tr button").first().click();
  await see(panel("or-detail"));
  await see(panel("or-detail").getByText("Filled 60 of 60"));
  // How many parts the matcher filled it in depends on the quoted sizes; the screen must show exactly those fills.
  const detail = await api("/orders/" + o.order_id);
  assert.equal(detail.fills.reduce((n, f) => n + f.quantity, 0), 60);
  assert.equal(await panel("or-detail").locator("table tbody tr").count(), detail.fills.length);
  await see(panel("or-detail").getByText("not exchange executions"));
  await shot("order-filled");
  await go("Overview");
  await see(page.locator(".stats-grid").getByText("₹0.00"));
  assert.equal((await api("/status")).ledger.imbalance_paise, 0);
});

test("a preview that fails a check is shown as rejected with reasons and cannot be approved", async () => {
  await fillTicket({ qty: 60, limit: "123.456", symbol: NSE });   // a pasted listing id needs no venue choice
  await see(page.locator(".banner.error, [role=alert]"));
  await fillTicket({ qty: 900000, limit: "123.60" });
  await see(text("Rejected. Nothing can be approved or dispatched."));
  assert.equal(await page.getByRole("button", { name: "Approve these exact terms" }).count(), 0);
  await shot("ticket-rejected");
});

test("amendment is cancel-and-replace: the remainder gets new terms that need their own approval", async () => {
  await advance("Replay 100 market events");
  const q = await zerodhaQuote();
  await fillTicket({ qty: 7, limit: rupees(q.ask_paise - 150) });
  await see(text("Approval ticket — AWAITING APPROVAL"));
  await page.getByRole("button", { name: "Approve these exact terms" }).click();
  await see(text("Approval ticket — APPROVED"));
  await page.getByRole("button", { name: "Submit simulated order" }).click();
  await see(panel("or-blotter").locator("table tbody tr").nth(1));
  await until("the resting order to be working", async () => (await api("/orders")).orders.some((o) => o.quantity === 7 && o.state === "SUBMITTED"));
  await page.getByRole("button", { name: "Refresh" }).click();
  await panel("or-blotter").locator("table tbody tr", { hasText: "SUBMITTED" }).locator("button").first().click();
  await see(panel("or-detail").getByText("A working order is never modified in place"));
  assert.equal(await page.locator("#or-replace").count(), 0, "a working order offered a replacement");
  await page.getByRole("button", { name: "Cancel remainder" }).click();
  await see(page.locator("#or-replace"), 20000);
  await page.getByLabel("New limit price (₹)").fill(rupees(q.ask_paise - 100));
  await shot("order-cancelled-replace-form");
  await advance("Replay 100 market events");
  await go("Orders and fills");
  await panel("or-blotter").locator("table tbody tr", { hasText: "CANCELLED" }).locator("button").first().click();
  await see(page.locator("#or-replace"));
  await page.getByLabel("New limit price (₹)").fill(rupees(q.ask_paise - 100));
  await page.getByRole("button", { name: "Preview replacement" }).click();
  await see(panel("tk-list").getByText("replaces", { exact: false }));
  await panel("tk-list").locator("table tbody tr", { hasText: "replaces" }).locator("button").first().click();
  await see(text("These are new terms and need their own approval"));
  await see(page.getByRole("button", { name: "Approve these exact terms" }));
  assert.equal((await api("/orders")).orders.length, 2, "proposing a replacement created an order");
  await shot("replacement-needs-approval");
});

test("research: an allowlisted tick-replay job with injected faults runs to a stored, research-only result", async () => {
  await go("Quant research");
  const select = page.getByLabel("Template (allowlisted)");
  await see(select);
  await select.selectOption({ label: "Deterministic tick replay with pause, resume and injected faults" });
  await page.getByRole("button", { name: "Queue job" }).click();
  await until("the replay job to finish", async () => (await api("/research/runs")).runs.some((r) => r.template_id === "market.replay" && r.status === "succeeded"), 60000);
  const runs = (await api("/research/runs")).runs.filter((r) => r.template_id === "market.replay");
  const run = await api("/research/runs/" + runs[0].run_id);
  assert.equal(run.run.research_only, true);
  assert.ok(run.run.result.items.length > 0 && run.run.result.items.length <= 40);
  await page.getByRole("button", { name: "Refresh" }).click();
  await see(page.locator("table tbody tr", { hasText: "market.replay" }));
  await shot("research-tick-replay");
  await go("Options lab");
  await see(text("research only", { exact: false }));
  assert.equal((await api("/orders")).orders.length, 2, "a research job created an order");
});

test("operations: reconciliation records a break, and the kill switch blocks new risk until it is cleared", async () => {
  await go("Operations");
  await page.getByRole("button", { name: "Reconcile against a perturbed note" }).click();
  await see(panel("op-recon").getByText("breaks", { exact: false }));
  await see(panel("op-cases").locator("table tbody tr"));
  await shot("reconciliation-break");
  const activate = page.getByRole("button", { name: "Activate kill switch" });
  assert.ok(await activate.isDisabled(), "the kill switch can be thrown without a reason");
  await page.getByLabel(/Reason \(required/).fill("ui test drill");
  await activate.click();
  await see(page.getByRole("status", { name: "Session status" }).getByText("KILL SWITCH ACTIVE"));
  await shot("kill-switch-active");
  await fillTicket({ qty: 5, limit: "123.60" });
  await see(page.locator(".banner", { hasText: /kill switch/i }));
  assert.equal(await page.getByRole("button", { name: "Approve these exact terms" }).count(), 0, "a proposal was approvable under the kill switch");
  await go("Operations");
  await page.getByLabel(/Reason \(required/).fill("drill complete");
  await page.getByRole("button", { name: "Clear kill switch" }).click();
  await until("the kill switch to clear", async () => !(await api("/status")).kill_switch.active);
});

test("connections: four synthetic broker accounts with their grants", async () => {
  await go("Connections");
  await see(panel("cn").locator("table tbody tr").nth(3));
  await shot("connections");
});

test("uncertain acknowledgement: with the matcher down the order is UNKNOWN, keeps its reservation and is not resent blindly", async () => {
  const matcher = (op) => JSON.parse(spawnSync("python3", [path.join(ROOT, "adapters", "paper-trading-platform", "adapter.py"), op],
    { input: "{}", env: process.env, encoding: "utf8", timeout: 120000 }).stdout);
  await advance("Replay 100 market events");
  const q = await zerodhaQuote();
  assert.equal(q.quality, "fresh", "the scenario stream has no fresh quote left for this test");
  matcher("stop");
  try {
    await fillTicket({ qty: 11, limit: rupees(q.ask_paise - 150) });
    await see(text("Approval ticket — AWAITING APPROVAL"));
    await page.getByRole("button", { name: "Approve these exact terms" }).click();
    await see(text("Approval ticket — APPROVED"));
    await page.getByRole("button", { name: "Submit simulated order" }).click();
    const mine = async () => (await api("/orders")).orders.find((o) => o.quantity === 11);
    await until("the order to be marked UNKNOWN", async () => (await mine())?.state === "UNKNOWN", 45000);
    const unknown = await api("/orders/" + (await mine()).order_id);
    assert.equal(unknown.reservation.status, "open", "the reservation was released while the outcome is unknown");
    assert.equal(unknown.fills.length, 0, "a fill was invented");
    await go("Orders and fills");
    await page.getByRole("button", { name: "Refresh" }).click();
    await panel("or-blotter").locator("table tbody tr", { hasText: "UNKNOWN" }).locator("button").first().click();
    await see(panel("or-detail").getByText("Outcome unknown. The reservation is kept"));
    assert.equal(await page.getByRole("button", { name: "Cancel remainder" }).count(), 0, "an UNKNOWN order offered a cancel");
    await shot("order-outcome-unknown");
    await new Promise((r) => setTimeout(r, 4000));
    assert.equal((await mine()).state, "UNKNOWN", "the order left UNKNOWN without evidence from the matcher");
  } finally {
    assert.equal(matcher("start").ok, true, "the matcher did not restart");
  }
  // Reconciled from the matcher's own evidence: it never held the order, so it is dispatched exactly once.
  await until("the order to be reconciled", async () => (await api("/orders")).orders.find((o) => o.quantity === 11)?.state === "SUBMITTED", 45000);
  const orderId = (await api("/orders")).orders.find((x) => x.quantity === 11).order_id;
  const held = matcher("state").result.orders.filter((o) => o.client_order_id === orderId);
  assert.equal(held.length, 1, "the matcher holds the order more or less than once");
  await go("Overview");
  assert.equal((await api("/status")).queues.unknown_orders, 0);
  assert.equal((await api("/status")).ledger.imbalance_paise, 0);
});

test("every form control has an accessible name and the current view is announced", async () => {
  for (const name of ["Approval ticket", "Operations", "Quant research"]) {
    await go(name);
    await settle();
    const unnamed = await page.evaluate(() => [...document.querySelectorAll("input, select, textarea")].filter((el) => {
      const labelled = el.labels && el.labels.length > 0;
      return !labelled && !el.getAttribute("aria-label") && !el.getAttribute("aria-labelledby");
    }).map((el) => el.outerHTML.slice(0, 80)));
    assert.deepEqual(unnamed, [], `unlabelled controls on ${name}`);
    assert.equal(await page.locator('nav.tabs button[aria-current="page"]').count(), 1);
  }
});

test("a viewer can look but cannot create a proposal", async () => {
  await page.getByRole("button", { name: "Sign out" }).click();
  await see(page.getByLabel("Fixture user"));
  await signIn("usr_viewer");
  const awaiting = async () => (await api("/proposals")).proposals.filter((p) => p.status === "AWAITING_APPROVAL").length;
  const ordersBefore = (await api("/orders")).orders.length;
  const before = await awaiting();
  await fillTicket({ qty: 5, limit: "123.60" });
  await see(page.locator(".banner.error, [role=alert]"));
  assert.equal(await page.getByRole("button", { name: "Approve these exact terms" }).count(), 0);
  assert.equal(await awaiting(), before, "a viewer created an approvable proposal");
  assert.equal((await api("/orders")).orders.length, ordersBefore, "a viewer created an order");
});

test("the page raised no script errors", () => {
  const unexpected = consoleErrors.filter((e) => !/status of (4\d\d|503)|Failed to load resource/.test(e));
  assert.deepEqual(unexpected, []);
});
