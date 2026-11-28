/**
 * Calls to the agent API and the policy gate, through the console's own
 * same-origin proxy. The browser never holds a service credential: the proxy
 * adds it. See `server/proxy.ts`.
 */

import type {
  AgentOutcome,
  DecideResponse,
  GateHealth,
  IntentRequest,
  PaperExecution,
  ProposalView,
  Reconstruction,
} from "./types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: Record<string, unknown> | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }

  /** Failed policy checks, when the gate refused on policy grounds. */
  get violations(): string[] {
    const list = this.details?.violations;
    return Array.isArray(list) ? list.filter((v): v is string => typeof v === "string") : [];
  }
}

async function call<T>(path: string, body?: unknown): Promise<T> {
  const init: RequestInit = {
    method: body === undefined ? "GET" : "POST",
    credentials: "omit",
    cache: "no-store",
    redirect: "error",
    headers:
      body === undefined
        ? { Accept: "application/json" }
        : { Accept: "application/json", "Content-Type": "application/json", "X-ATP-Console": "1" },
  };
  if (body !== undefined) init.body = JSON.stringify(body);

  let response: Response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", "The request did not reach the console's server.");
  }
  let data: unknown;
  try {
    data = await response.json();
  } catch {
    throw new ApiError(response.status, "BAD_RESPONSE", "The service sent something that is not JSON.");
  }
  if (!response.ok) {
    const error = (data as { error?: { code?: unknown; message?: unknown; details?: unknown } } | null)?.error;
    throw new ApiError(
      response.status,
      typeof error?.code === "string" ? error.code : "UNKNOWN",
      typeof error?.message === "string" ? error.message : `The request failed with HTTP ${response.status}.`,
      error?.details && typeof error.details === "object" ? (error.details as Record<string, unknown>) : null,
    );
  }
  return data as T;
}

const id = (value: string): string => encodeURIComponent(value);

export const api = {
  submitIntent: (request: IntentRequest) => call<AgentOutcome>("/agent/v1/intents", request),
  health: () => call<GateHealth>("/gate/healthz"),
  proposals: async () => (await call<{ proposals: ProposalView[] }>("/gate/v1/proposals")).proposals,
  proposal: (proposalId: string) => call<ProposalView>(`/gate/v1/proposals/${id(proposalId)}`),
  decide: (proposalId: string, termsHash: string, decision: "APPROVE" | "REJECT") =>
    call<DecideResponse>("/gate/v1/approvals", { proposal_id: proposalId, terms_hash: termsHash, decision }),
  execute: (proposalId: string, approvalToken: string, termsHash: string) =>
    call<PaperExecution>("/gate/v1/executions", {
      proposal_id: proposalId,
      approval_token: approvalToken,
      terms_hash: termsHash,
    }),
  execution: (executionId: string) => call<PaperExecution>(`/gate/v1/executions/${id(executionId)}`),
  reconstruct: (proposalId: string) => call<Reconstruction>(`/gate/v1/audit/reconstruct?proposal_id=${id(proposalId)}`),
  killSwitch: (active: boolean) => call<unknown>("/gate/v1/kill-switch", { active }),
};

export type Api = typeof api;
