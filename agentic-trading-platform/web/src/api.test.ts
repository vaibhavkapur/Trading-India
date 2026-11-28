import { afterEach, describe, expect, it, vi } from "vitest";

import { api, ApiError } from "./api";

function respond(status: number, body: unknown): Response {
  return new Response(typeof body === "string" ? body : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function mockFetch(response: Response | Error) {
  const mock = vi.fn(async (_input: RequestInfo | URL, _init?: RequestInit) => {
    if (response instanceof Error) throw response;
    return response;
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("requests", () => {
  it("sends an approval for one proposal and one hash, through the same-origin proxy", async () => {
    const fetchMock = mockFetch(respond(200, { proposal: {}, approval: {}, approval_token: "t" }));
    await api.decide("prop-1", "sha256:abc", "APPROVE");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/gate/v1/approvals");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toEqual({ proposal_id: "prop-1", terms_hash: "sha256:abc", decision: "APPROVE" });
    const headers = init?.headers as Record<string, string>;
    expect(headers["X-ATP-Console"]).toBe("1");
    expect(headers["Content-Type"]).toBe("application/json");
    // The browser holds no service credential and sends no cookies.
    expect(Object.keys(headers).map((h) => h.toLowerCase())).not.toContain("authorization");
    expect(init?.credentials).toBe("omit");
    expect(init?.redirect).toBe("error");
  });

  it.each([
    ["submitIntent", () => api.submitIntent({ text: "Buy 10", selections: { instrument_key: "NSE:MERUBANK" }, supersedes: null }), "POST", "/agent/v1/intents"],
    ["health", () => api.health(), "GET", "/gate/healthz"],
    ["proposal", () => api.proposal("prop-1"), "GET", "/gate/v1/proposals/prop-1"],
    ["execute", () => api.execute("prop-1", "tok", "sha256:abc"), "POST", "/gate/v1/executions"],
    ["execution", () => api.execution("exe_000001"), "GET", "/gate/v1/executions/exe_000001"],
    ["reconstruct", () => api.reconstruct("prop-1"), "GET", "/gate/v1/audit/reconstruct?proposal_id=prop-1"],
    ["killSwitch", () => api.killSwitch(true), "POST", "/gate/v1/kill-switch"],
  ] as [string, () => Promise<unknown>, string, string][])("%s -> %s %s", async (_name, call, method, path) => {
    const fetchMock = mockFetch(respond(200, {}));
    await call();
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe(path);
    expect(init?.method).toBe(method);
    if (method === "GET") expect(init?.body).toBeUndefined();
  });

  it("puts the approval token in the request body only", async () => {
    const fetchMock = mockFetch(respond(200, {}));
    await api.execute("prop-1", "apv1.apr_1.synthetic", "sha256:abc");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(String(url)).not.toContain("apv1");
    expect(JSON.stringify(init?.headers)).not.toContain("apv1");
    expect(JSON.parse(String(init?.body)).approval_token).toBe("apv1.apr_1.synthetic");
  });

  it("unwraps the proposal list", async () => {
    mockFetch(respond(200, { proposals: [{ status: "APPROVED" }] }));
    expect(await api.proposals()).toEqual([{ status: "APPROVED" }]);
  });
});

describe("failures", () => {
  it("turns the services' error envelope into an ApiError", async () => {
    mockFetch(
      respond(409, { error: { code: "POLICY_DENIED", message: "policy checks failed", details: { violations: ["QUOTE_FRESH", 7] } } }),
    );
    const error = await api.execute("prop-1", "t", "sha256:abc").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect([apiError.status, apiError.code, apiError.message]).toEqual([409, "POLICY_DENIED", "policy checks failed"]);
    expect(apiError.violations).toEqual(["QUOTE_FRESH"]);
  });

  it.each([
    ["an error without an envelope", respond(500, { nope: true }), 500, "UNKNOWN"],
    ["an error that is not JSON", respond(502, "<html>bad gateway</html>"), 502, "BAD_RESPONSE"],
    ["a success that is not JSON", respond(200, "<html>ok</html>"), 200, "BAD_RESPONSE"],
    ["a null error body", respond(400, "null"), 400, "UNKNOWN"],
  ] as [string, Response, number, string][])("%s is still an ApiError", async (_name, response, status, code) => {
    mockFetch(response);
    const error = (await api.health().catch((e: unknown) => e)) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect([error.status, error.code]).toEqual([status, code]);
    expect(error.violations).toEqual([]);
  });

  it("reports a request that never arrived", async () => {
    mockFetch(new TypeError("fetch failed"));
    const error = (await api.health().catch((e: unknown) => e)) as ApiError;
    expect([error.status, error.code]).toEqual([0, "NETWORK_ERROR"]);
  });
});
