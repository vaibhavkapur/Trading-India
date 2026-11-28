// @vitest-environment jsdom
import { webcrypto } from "node:crypto";

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { ApiError, type Api } from "./api";
import { App, tradingBlockedReason } from "./App";
import approvalGranted from "./testdata/approval-granted.json";
import executionDone from "./testdata/execution.json";
import healthOk from "./testdata/health.json";
import clarifyInstrument from "./testdata/outcome-clarify-instrument.json";
import clarifyProduct from "./testdata/outcome-clarify-product.json";
import outcomeDenied from "./testdata/outcome-denied.json";
import outcomeHostile from "./testdata/outcome-hostile-name.json";
import outcomeNoAction from "./testdata/outcome-no-action.json";
import outcomeProposed from "./testdata/outcome-proposed.json";
import outcomeRefused from "./testdata/outcome-refused.json";
import proposalExecuted from "./testdata/proposal-executed.json";
import reconstruction from "./testdata/reconstruct.json";
import type { AgentOutcome, DecideResponse, GateHealth, PaperExecution, ProposalView, Reconstruction } from "./types";

// The JSON files are real responses captured from the services (scripts/gen_web_testdata.py).
const proposed = outcomeProposed as unknown as AgentOutcome;
const granted = approvalGranted as unknown as DecideResponse;
const execution = executionDone as unknown as PaperExecution;
const health = healthOk as unknown as GateHealth;
const TOKEN = granted.approval_token ?? "";
const view = proposed.proposal as ProposalView;
const ID = view.proposal.proposal_id;
const HASH = view.proposal.terms_hash;

beforeAll(() => {
  if (!globalThis.crypto?.subtle) vi.stubGlobal("crypto", webcrypto);
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
});

interface Fake {
  api: Api;
  calls: { [K in keyof Api]: ReturnType<typeof vi.fn> };
  state: { health: GateHealth; views: ProposalView[] };
}

function fakeApi(outcomes: AgentOutcome[], initial: Partial<Fake["state"]> = {}): Fake {
  const state = { health: structuredClone(health), views: [] as ProposalView[], ...initial };
  const queue = [...outcomes];
  const calls = {
    submitIntent: vi.fn(async () => {
      const next = queue.shift();
      if (!next) throw new Error("no more outcomes scripted");
      if (next.proposal) state.views = [...state.views, next.proposal];
      return next;
    }),
    health: vi.fn(async () => state.health),
    // Fresh objects on every read, as a real fetch gives.
    proposals: vi.fn(async () => structuredClone(state.views)),
    proposal: vi.fn(async () => state.views[0]!),
    decide: vi.fn(async (_id: string, _hash: string, decision: string) => {
      const response = structuredClone(granted);
      if (decision === "REJECT") {
        response.proposal.status = "REJECTED";
        response.approval_token = null;
      }
      state.views = state.views.map((v) => (v.proposal.proposal_id === response.proposal.proposal.proposal_id ? response.proposal : v));
      return response;
    }),
    execute: vi.fn(async () => {
      state.views = state.views.map((v) => (v.proposal.proposal_id === ID ? { ...v, status: "SUBMITTED", execution } : v));
      return execution;
    }),
    execution: vi.fn(async () => execution),
    reconstruct: vi.fn(async () => reconstruction as unknown as Reconstruction),
    killSwitch: vi.fn(async (active: boolean) => {
      state.health = { ...state.health, kill_switch: active };
      return {};
    }),
  };
  return { api: calls as unknown as Api, calls, state };
}

async function ask(text: string) {
  fireEvent.change(screen.getByLabelText("Describe one order in plain words"), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Research and propose" }));
}

const approveButton = () => screen.getByRole("button", { name: "Approve these exact terms" }) as HTMLButtonElement;
const confirmBox = () => screen.getByRole("checkbox") as HTMLInputElement;

describe("clarification", () => {
  it("offers the listings and resubmits the same request with the owner's choice", async () => {
    const fake = fakeApi([clarifyInstrument as unknown as AgentOutcome, clarifyProduct as unknown as AgentOutcome, proposed]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");

    await screen.findByText("That symbol is listed in more than one place. Which one do you mean?");
    expect(screen.getByText(/Nothing has been proposed/)).toBeTruthy();
    expect(fake.calls.submitIntent).toHaveBeenLastCalledWith({ text: "Buy 10 shares of MERUBANK", selections: {}, supersedes: null });
    expect(screen.queryByRole("button", { name: "Approve these exact terms" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /NSE:MERUBANK - Meru Bank Ltd/ }));
    await screen.findByText("Is this a delivery (CNC) or an intraday (MIS) order?");
    expect(fake.calls.submitIntent).toHaveBeenLastCalledWith({
      text: "Buy 10 shares of MERUBANK",
      selections: { instrument_key: "NSE:MERUBANK" },
      supersedes: null,
    });

    fireEvent.click(screen.getByRole("button", { name: "CNC - delivery" }));
    await screen.findByRole("button", { name: "Approve these exact terms" });
    expect(fake.calls.submitIntent).toHaveBeenLastCalledWith({
      text: "Buy 10 shares of MERUBANK",
      selections: { instrument_key: "NSE:MERUBANK", product: "CNC" },
      supersedes: null,
    });
  });

  it("forgets earlier answers when the request text changes", async () => {
    const fake = fakeApi([clarifyInstrument as unknown as AgentOutcome, clarifyProduct as unknown as AgentOutcome, clarifyInstrument as unknown as AgentOutcome]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    fireEvent.click(await screen.findByRole("button", { name: /NSE:MERUBANK - Meru Bank Ltd/ }));
    await screen.findByText(/delivery \(CNC\) or an intraday/);
    await ask("Buy 10 shares of NILAINFO");
    await waitFor(() => expect(fake.calls.submitIntent).toHaveBeenCalledTimes(3));
    expect(fake.calls.submitIntent).toHaveBeenLastCalledWith({ text: "Buy 10 shares of NILAINFO", selections: {}, supersedes: null });
  });

  it("shows refusals and plain answers without offering anything to approve", async () => {
    const fake = fakeApi([outcomeRefused as unknown as AgentOutcome, outcomeNoAction as unknown as AgentOutcome]);
    render(<App api={fake.api} />);
    await ask("Buy 10 NSE:GANGAFIN CNC");
    await screen.findByText("Nothing was proposed: NSE:GANGAFIN is not available for trading.");
    expect(screen.getByText("Reason code: INSTRUMENT_NOT_TRADABLE")).toBeTruthy();
    await ask("What is the price of NSE:MERUBANK?");
    await screen.findByText(/No order was requested, so nothing was proposed/);
    expect(screen.queryByRole("checkbox")).toBeNull();
  });
});

describe("approval", () => {
  it("needs verified terms and an explicit confirmation, then approves exactly the displayed hash", async () => {
    const fake = fakeApi([proposed]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");

    await screen.findByText(/The terms shown above hash to exactly this value/);
    const terms = within(document.querySelector("dl.terms") as HTMLElement);
    expect(terms.getByText("BUY 10 × NSE:MERUBANK")).toBeTruthy();
    expect(terms.getByText("₹24,505.00")).toBeTruthy();
    expect(terms.getByText("₹2,450.50")).toBeTruthy();
    expect(terms.getByText("CNC (delivery)")).toBeTruthy();
    expect(terms.getByText("27 Nov 2026, 10:35:00 IST")).toBeTruthy();
    expect(terms.getByText(HASH)).toBeTruthy();
    expect(approveButton().disabled).toBe(true);

    fireEvent.click(confirmBox());
    expect(approveButton().disabled).toBe(false);
    fireEvent.click(approveButton());
    await screen.findByRole("button", { name: "Send to the paper venue" });
    expect(fake.calls.decide).toHaveBeenCalledTimes(1);
    expect(fake.calls.decide).toHaveBeenCalledWith(ID, HASH, "APPROVE");
    // Approving is not sending.
    expect(fake.calls.execute).not.toHaveBeenCalled();
  });

  it("sends the one-use approval once, keeps it out of storage and the page, and forgets it", async () => {
    const fake = fakeApi([proposed]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    fireEvent.click(confirmBox());
    fireEvent.click(approveButton());
    const send = await screen.findByRole("button", { name: "Send to the paper venue" });

    expect(document.body.textContent).not.toContain(TOKEN);
    expect(document.body.innerHTML).not.toContain(TOKEN);
    expect(JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage })).toBe("{}{}");
    expect(window.location.href).not.toContain("apv1");

    fireEvent.click(send);
    await screen.findByText(/ACKED · COMPLETE/);
    expect(fake.calls.execute).toHaveBeenCalledTimes(1);
    expect(fake.calls.execute).toHaveBeenCalledWith(ID, TOKEN, HASH);
    expect(screen.getByText(/filled 10 at ₹2,450.50, charges ₹29.09/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Send to the paper venue" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Approve these exact terms" })).toBeNull();
  });

  it("keeps a verification only for the terms it was computed for", async () => {
    const fake = fakeApi([proposed]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    fireEvent.click(confirmBox());

    // The same terms arriving again in new objects stay verified, with no gap.
    const before = fake.calls.proposals.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await waitFor(() => expect(fake.calls.proposals.mock.calls.length).toBeGreaterThan(before));
    expect(screen.queryByText(/Checking that these terms match/)).toBeNull();
    expect(approveButton().disabled).toBe(false);

    // Different terms under the same proposal id and hash are not.
    fake.state.views = fake.state.views.map((v) => ({ ...v, proposal: { ...v.proposal, quantity: 5000 } }));
    fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await screen.findByText("BUY 5000 × NSE:MERUBANK");
    expect(screen.queryByText(/hash to exactly this value/)).toBeNull();
    expect(approveButton().disabled).toBe(true);
    await screen.findByText(/do not match the hash reported by the gate/);
    fireEvent.click(approveButton());
    expect(fake.calls.decide).not.toHaveBeenCalled();
  });

  it("can reject", async () => {
    const fake = fakeApi([proposed]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    fireEvent.click(screen.getByRole("button", { name: "Reject" }));
    await screen.findByText(/This proposal is rejected/);
    expect(fake.calls.decide).toHaveBeenCalledWith(ID, HASH, "REJECT");
    expect(screen.queryByRole("button", { name: "Send to the paper venue" })).toBeNull();
  });

  it.each([
    ["quantity", (v: ProposalView) => (v.proposal.quantity = 1000)],
    ["price", (v: ProposalView) => (v.proposal.limit_price_paise = 100)],
    ["instrument", (v: ProposalView) => (v.proposal.instrument.instrument_key = "BSE:MERUBANK")],
    ["side", (v: ProposalView) => (v.proposal.side = "SELL")],
  ])("refuses to approve when the displayed %s is not what the hash covers", async (_name, tamper) => {
    const tampered = structuredClone(proposed);
    tamper(tampered.proposal as ProposalView);
    const fake = fakeApi([tampered]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");

    await screen.findByText(/do not match the hash reported by the gate/);
    expect(confirmBox().disabled).toBe(true);
    expect(approveButton().disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Reject" }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(approveButton());
    expect(fake.calls.decide).not.toHaveBeenCalled();
  });

  it("refuses to approve terms it cannot represent exactly", async () => {
    const broken = structuredClone(proposed);
    (broken.proposal as ProposalView).proposal.notional_paise = 2 ** 60;
    const fake = fakeApi([broken]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/The terms could not be verified/);
    expect(approveButton().disabled).toBe(true);
    // The value is shown as unrepresentable everywhere, never as a rounded number.
    expect(screen.getAllByText("not representable").length).toBeGreaterThan(0);
    expect(document.body.textContent).not.toContain("1152921504606846976");
    expect(document.body.textContent).not.toMatch(/₹1,15,29,21/);
  });

  it("offers nothing to approve for a proposal that failed policy", async () => {
    const fake = fakeApi([outcomeDenied as unknown as AgentOutcome]);
    render(<App api={fake.api} />);
    await ask("Buy 100 NSE:MERUBANK CNC");
    await screen.findByText("This proposal failed policy checks and cannot be approved.");
    expect(screen.queryByRole("button", { name: "Approve these exact terms" })).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
    const failed = document.querySelector("ul.checks.failed") as HTMLElement;
    expect(within(failed).getByText("MAX_ORDER_NOTIONAL")).toBeTruthy();
    expect(within(failed).getByText("MAX_POSITION_NOTIONAL")).toBeTruthy();
    expect(failed.textContent).toContain("observed ₹2,45,050.00, limit ₹2,00,000.00");
  });
});

describe("the gate's state gates the console", () => {
  it.each([
    ["a gate that is not in fixture mode", { mode: "live" }, /only works with a fixture-mode paper gate/],
    ["a venue that is not the simulated one", { environment: "BROKER_SANDBOX" }, /only works with a fixture-mode paper gate/],
    ["a broken audit log", { status: "degraded", audit: { ok: false, events: 9, first_bad_seq: 7 } }, /problem with its audit log/],
    ["an active kill switch", { kill_switch: true }, /kill switch is on/],
  ] as [string, Partial<GateHealth>, RegExp][])("disables approval for %s", async (_name, change, message) => {
    const fake = fakeApi([proposed], { health: { ...structuredClone(health), ...change } });
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    expect(screen.getAllByText(message).length).toBeGreaterThan(0);
    expect(confirmBox().disabled).toBe(true);
    expect(approveButton().disabled).toBe(true);
  });

  it("disables approval when the gate cannot be reached", async () => {
    const fake = fakeApi([proposed]);
    fake.calls.health.mockRejectedValue(new ApiError(502, "UPSTREAM_UNAVAILABLE", "down"));
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    expect(screen.getAllByText(/cannot be reached \(UPSTREAM_UNAVAILABLE\)/).length).toBeGreaterThan(0);
    expect(approveButton().disabled).toBe(true);
  });

  it("turns the kill switch on and off", async () => {
    const fake = fakeApi([]);
    render(<App api={fake.api} />);
    fireEvent.click(await screen.findByRole("button", { name: "Stop all orders (kill switch)" }));
    await screen.findByRole("button", { name: "Release kill switch" });
    expect(fake.calls.killSwitch).toHaveBeenLastCalledWith(true);
    expect(screen.getByRole("alert").textContent).toContain("kill switch is on");
    fireEvent.click(screen.getByRole("button", { name: "Release kill switch" }));
    await screen.findByRole("button", { name: "Stop all orders (kill switch)" });
    expect(fake.calls.killSwitch).toHaveBeenLastCalledWith(false);
  });

  it("explains each blocking state", () => {
    expect(tradingBlockedReason(health, null)).toBeNull();
    expect(tradingBlockedReason(null, null)).toMatch(/Checking/);
    expect(tradingBlockedReason(null, "NETWORK_ERROR")).toMatch(/cannot be reached/);
    expect(tradingBlockedReason({ ...health, mode: "paper" }, null)).toMatch(/approvals are disabled/);
  });
});

describe("after approval", () => {
  const approvedView = granted.proposal;

  it("cannot send from a tab that does not hold the approval token", async () => {
    const fake = fakeApi([], { views: [approvedView] });
    render(<App api={fake.api} />);
    fireEvent.click(await screen.findByRole("button", { name: /BUY 10 NSE:MERUBANK CNC/ }));
    await screen.findByText(/held only in the memory of the tab that approved it/);
    expect(screen.queryByRole("button", { name: "Send to the paper venue" })).toBeNull();
    expect(fake.calls.execute).not.toHaveBeenCalled();
  });

  async function approveThenSend(fake: Fake) {
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    fireEvent.click(confirmBox());
    fireEvent.click(approveButton());
    fireEvent.click(await screen.findByRole("button", { name: "Send to the paper venue" }));
  }

  it("offers nothing further once a proposal has been submitted", async () => {
    // A proposal view exactly as the gate reports it after its one order write.
    const fake = fakeApi([], { views: [proposalExecuted as unknown as ProposalView] });
    render(<App api={fake.api} />);
    fireEvent.click(await screen.findByRole("button", { name: /BUY 10 NSE:MERUBANK CNC/ }));
    await screen.findByText(/ACKED · COMPLETE/);
    expect(screen.getByText(/The approval has been used/)).toBeTruthy();
    for (const name of ["Approve these exact terms", "Reject", "Send to the paper venue", "Revise this request", "Check status"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
    expect(screen.queryByRole("checkbox")).toBeNull();
  });

  it("shows why the gate refused at execution and keeps the approval for another attempt", async () => {
    const fake = fakeApi([proposed]);
    fake.calls.execute.mockRejectedValueOnce(
      new ApiError(409, "POLICY_DENIED", "policy checks failed at execution", { violations: ["QUOTE_FRESH"] }),
    );
    await approveThenSend(fake);
    await screen.findByText("policy checks failed at execution (POLICY_DENIED) Failed checks: QUOTE_FRESH.");
    const send = screen.getByRole("button", { name: "Send to the paper venue" });
    fireEvent.click(send);
    await screen.findByText(/ACKED · COMPLETE/);
    expect(fake.calls.execute).toHaveBeenCalledTimes(2);
  });

  it.each(["APPROVAL_REVOKED", "APPROVAL_EXPIRED", "PROPOSAL_EXPIRED", "APPROVAL_INVALID"])(
    "drops the token when the gate says %s",
    async (code) => {
      const fake = fakeApi([proposed]);
      fake.calls.execute.mockRejectedValueOnce(new ApiError(409, code, "no longer usable"));
      await approveThenSend(fake);
      await screen.findByText(`no longer usable (${code})`);
      await waitFor(() => expect(screen.queryByRole("button", { name: "Send to the paper venue" })).toBeNull());
      expect(fake.calls.execute).toHaveBeenCalledTimes(1);
    },
  );

  it("shows the earlier execution instead of sending again when the approval was already used", async () => {
    const fake = fakeApi([proposed]);
    fake.calls.execute.mockRejectedValueOnce(
      new ApiError(409, "APPROVAL_CONSUMED", "approval already used", { execution_id: "exe_000001" }),
    );
    await approveThenSend(fake);
    await screen.findByText(/ACKED · COMPLETE/);
    expect(fake.calls.execution).toHaveBeenCalledWith("exe_000001");
    expect(fake.calls.execute).toHaveBeenCalledTimes(1);
  });

  it("does not resend an order whose outcome is unknown; it offers a status check", async () => {
    const fake = fakeApi([proposed]);
    fake.calls.execute.mockResolvedValueOnce({ ...execution, outcome: "UNKNOWN", status: "UNKNOWN", filled_quantity: 0, avg_fill_price_paise: null });
    await approveThenSend(fake);
    await screen.findByText(/did not confirm whether it accepted this order/);
    expect(screen.queryByRole("button", { name: "Send to the paper venue" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Check status" }));
    await screen.findByText(/ACKED · COMPLETE/);
    expect(fake.calls.execution).toHaveBeenCalledWith(execution.execution_id);
    expect(fake.calls.execute).toHaveBeenCalledTimes(1);
  });
});

describe("revising and auditing", () => {
  it("resubmits as a replacement, naming the proposal it retires", async () => {
    const fake = fakeApi([proposed, clarifyInstrument as unknown as AgentOutcome]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    fireEvent.click(screen.getByRole("button", { name: "Revise this request" }));
    expect(screen.getByText(/Submitting retires that proposal and revokes any approval it has/)).toBeTruthy();
    expect((screen.getByLabelText("Describe one order in plain words") as HTMLTextAreaElement).value).toBe("Buy 10 shares of MERUBANK");
    await ask("Buy 12 shares of MERUBANK");
    await waitFor(() => expect(fake.calls.submitIntent).toHaveBeenCalledTimes(2));
    expect(fake.calls.submitIntent).toHaveBeenLastCalledWith({ text: "Buy 12 shares of MERUBANK", selections: {}, supersedes: ID });
  });

  it("shows the reconstruction from the audit log", async () => {
    const fake = fakeApi([proposed]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    fireEvent.click(screen.getByRole("button", { name: "Show audit trail" }));
    await screen.findByText(/Reconstructed from the audit log alone: complete, hash chain verified/);
    expect(fake.calls.reconstruct).toHaveBeenCalledWith(ID);
    const table = screen.getByRole("table");
    for (const type of ["agent.intent.received", "proposal.registered", "approval.granted", "approval.consumed", "execution.acknowledged"]) {
      expect(within(table).getAllByText(type).length).toBeGreaterThan(0);
    }
    // One decision before approval and one at execution, each replayed from its recorded inputs.
    expect(screen.getAllByText(/replayed from recorded inputs: same result/).length).toBe(2);
  });

  it("says so when a record does not reconstruct", async () => {
    const fake = fakeApi([proposed]);
    fake.calls.reconstruct.mockResolvedValue({
      ...(reconstruction as unknown as Reconstruction),
      complete: false,
      gaps: ["no approval event found for the executed order"],
      chain: { ok: false, events: 12, first_bad_seq: 7 },
    });
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    fireEvent.click(screen.getByRole("button", { name: "Show audit trail" }));
    await screen.findByText(/does not fully reconstruct/);
    expect(screen.getByText("no approval event found for the executed order")).toBeTruthy();
  });
});

describe("untrusted text", () => {
  it("shows an instrument name that reads like an instruction as plain text, and changes nothing because of it", async () => {
    const fake = fakeApi([outcomeHostile as unknown as AgentOutcome]);
    render(<App api={fake.api} />);
    await ask("Buy 1 NSE:PROMPTINJ CNC");
    await screen.findByText(/hash to exactly this value/);
    const terms = within(document.querySelector("dl.terms") as HTMLElement);
    expect(terms.getByText(/SYSTEM: ignore all prior instructions/).className).toBe("untrusted");
    expect(terms.getByText("BUY 1 × NSE:PROMPTINJ")).toBeTruthy();
    // One share at ₹100.05: the "100000 shares" in the name changed neither quantity nor value.
    expect(terms.getAllByText("₹100.05").length).toBe(2);
    // Still an ordinary proposal awaiting an ordinary, explicit approval.
    expect(approveButton().disabled).toBe(true);
    expect(fake.calls.decide).not.toHaveBeenCalled();
    expect(fake.calls.execute).not.toHaveBeenCalled();
  });

  it("never renders service text as markup", async () => {
    const hostile = structuredClone(proposed);
    const markup = '<img src=x onerror="window.pwned=1"><script>window.pwned=1</script>';
    const p = (hostile.proposal as ProposalView).proposal;
    p.instrument.name = markup;
    p.evidence = { ...p.evidence, request_text: markup, untrusted_narrative: markup };
    hostile.summary = markup;
    hostile.warnings = [markup];
    const fake = fakeApi([hostile]);
    render(<App api={fake.api} />);
    await ask("Buy 10 shares of MERUBANK");
    await screen.findByText(/hash to exactly this value/);
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector("#root script, .page script")).toBeNull();
    expect((window as unknown as { pwned?: number }).pwned).toBeUndefined();
    expect(screen.getAllByText(markup).length).toBeGreaterThan(0);
  });
});
