import { describe, expect, it } from "vitest";

import { hostname, judge, ROUTES, type RequestFacts } from "./guard";

const HOST = "127.0.0.1:5173";

function get(url: string, headers: RequestFacts["headers"] = {}): RequestFacts {
  return { method: "GET", url, headers: { host: HOST, ...headers } };
}

function post(url: string, headers: RequestFacts["headers"] = {}): RequestFacts {
  return {
    method: "POST",
    url,
    headers: { host: HOST, origin: `http://${HOST}`, "content-type": "application/json", "x-atp-console": "1", ...headers },
  };
}

function code(facts: RequestFacts): string {
  const verdict = judge(facts);
  if (verdict === null) return "NOT_PROXIED";
  return verdict.allow ? `ALLOW ${verdict.upstream} ${verdict.path}` : verdict.code;
}

describe("what the console proxy forwards", () => {
  it.each([
    [get("/agent/healthz"), "ALLOW agent /healthz"],
    [get("/agent/v1/tools"), "ALLOW agent /v1/tools"],
    [post("/agent/v1/intents"), "ALLOW agent /v1/intents"],
    [get("/gate/healthz"), "ALLOW gate /healthz"],
    [get("/gate/v1/time"), "ALLOW gate /v1/time"],
    [get("/gate/v1/policy"), "ALLOW gate /v1/policy"],
    [get("/gate/v1/proposals"), "ALLOW gate /v1/proposals"],
    [get("/gate/v1/proposals/prop-0a1b2c"), "ALLOW gate /v1/proposals/prop-0a1b2c"],
    [post("/gate/v1/approvals"), "ALLOW gate /v1/approvals"],
    [post("/gate/v1/executions"), "ALLOW gate /v1/executions"],
    [get("/gate/v1/executions/exe_000001"), "ALLOW gate /v1/executions/exe_000001"],
    [get("/gate/v1/audit/verify"), "ALLOW gate /v1/audit/verify"],
    [get("/gate/v1/audit/reconstruct?proposal_id=prop-0a1b2c"), "ALLOW gate /v1/audit/reconstruct?proposal_id=prop-0a1b2c"],
    [post("/gate/v1/kill-switch"), "ALLOW gate /v1/kill-switch"],
  ])("%#: allowed", (facts, expected) => {
    expect(code(facts)).toBe(expected);
  });

  it("leaves pages and assets to the dev server", () => {
    for (const url of ["/", "/src/main.tsx", "/agent", "/gate", "/gateway/x", "/agents/v1/intents", ""]) {
      expect(code(get(url))).toBe("NOT_PROXIED");
    }
    expect(judge({ method: "GET", url: undefined, headers: {} })).toBeNull();
  });
});

describe("what it refuses", () => {
  it.each([
    // The approver credential must not reach anything the console does not need.
    [post("/gate/v1/proposals"), "ROUTE_NOT_ALLOWED"],
    [post("/gate/v1/audit/events"), "ROUTE_NOT_ALLOWED"],
    [get("/gate/v1/audit/events"), "ROUTE_NOT_ALLOWED"],
    [post("/gate/fixture/v1/reset"), "ROUTE_NOT_ALLOWED"],
    [post("/gate/fixture/v1/faults"), "ROUTE_NOT_ALLOWED"],
    [post("/gate/fixture/v1/clock/advance"), "ROUTE_NOT_ALLOWED"],
    [get("/gate/sandbox/v1/orders"), "ROUTE_NOT_ALLOWED"],
    [post("/gate/sandbox/v1/orders"), "ROUTE_NOT_ALLOWED"],
    [get("/gate/metrics"), "ROUTE_NOT_ALLOWED"],
    [get("/agent/metrics"), "ROUTE_NOT_ALLOWED"],
    // The agent has no approval or execution route, and the proxy does not pretend otherwise.
    [post("/agent/v1/approvals"), "ROUTE_NOT_ALLOWED"],
    [post("/agent/v1/executions"), "ROUTE_NOT_ALLOWED"],
    // Wrong method.
    [get("/gate/v1/approvals"), "ROUTE_NOT_ALLOWED"],
    [get("/gate/v1/executions"), "ROUTE_NOT_ALLOWED"],
    [post("/gate/v1/proposals/prop-1"), "ROUTE_NOT_ALLOWED"],
    [{ ...post("/gate/v1/approvals"), method: "PUT" }, "ROUTE_NOT_ALLOWED"],
    [{ ...post("/gate/v1/approvals"), method: "DELETE" }, "ROUTE_NOT_ALLOWED"],
    [{ ...get("/gate/v1/proposals"), method: "OPTIONS" }, "ROUTE_NOT_ALLOWED"],
    [{ ...get("/gate/v1/proposals"), method: undefined }, "ROUTE_NOT_ALLOWED"],
    // Path tricks.
    [get("/gate/v1/proposals/../approvals"), "BAD_PATH"],
    [get("/gate/v1/proposals/%2e%2e/approvals"), "BAD_PATH"],
    [get("/gate//v1/proposals"), "BAD_PATH"],
    [get("/gate/v1/proposals/a%2fb"), "BAD_PATH"],
    [get("/gate/v1/proposals\\..\\approvals"), "BAD_PATH"],
    [get("/gate/v1/proposals;x=1"), "BAD_PATH"],
    [get("/gate/v1/proposals#frag"), "BAD_PATH"],
    [get("/gate/v1/proposals/ a"), "BAD_PATH"],
    [get("/gate/v1/proposals/é"), "BAD_PATH"],
    [get("/gate/v1/proposals/a/b"), "ROUTE_NOT_ALLOWED"],
    [get(`/gate/v1/proposals/${"a".repeat(97)}`), "ROUTE_NOT_ALLOWED"],
    [get("/gate/v1/proposals/"), "ROUTE_NOT_ALLOWED"],
    [get("/gate/V1/PROPOSALS"), "ROUTE_NOT_ALLOWED"],
    // Query strings only where one is expected, and only the expected one.
    [get("/gate/v1/proposals?limit=5"), "BAD_QUERY"],
    [get("/gate/v1/audit/reconstruct?proposal_id=a&x=1"), "BAD_QUERY"],
    [get("/gate/v1/audit/reconstruct?correlation_id=a"), "BAD_QUERY"],
    [get("/gate/v1/audit/reconstruct?"), "BAD_QUERY"],
    [post("/gate/v1/approvals?decision=APPROVE"), "BAD_QUERY"],
  ])("%#: refused", (facts, expected) => {
    expect(code(facts)).toBe(expected);
  });
});

describe("requests from anywhere but the console itself", () => {
  it.each([
    ["another site's origin", post("/gate/v1/approvals", { origin: "https://evil.example" }), "CROSS_ORIGIN"],
    ["null origin (sandboxed frame)", post("/gate/v1/approvals", { origin: "null" }), "CROSS_ORIGIN"],
    ["same host, other port", post("/gate/v1/approvals", { origin: "http://127.0.0.1:9999" }), "CROSS_ORIGIN"],
    ["https lookalike", post("/gate/v1/approvals", { origin: `https://${HOST}` }), "CROSS_ORIGIN"],
    ["localhost page against 127.0.0.1", post("/gate/v1/approvals", { origin: "http://localhost:5173" }), "CROSS_ORIGIN"],
    ["cross-site fetch metadata", post("/gate/v1/approvals", { "sec-fetch-site": "cross-site" }), "CROSS_SITE"],
    ["same-site fetch metadata", post("/gate/v1/approvals", { "sec-fetch-site": "same-site" }), "CROSS_SITE"],
    ["address-bar style POST", post("/gate/v1/approvals", { "sec-fetch-site": "none" }), "CROSS_SITE"],
    ["cross-site read", get("/gate/v1/proposals", { "sec-fetch-site": "cross-site" }), "CROSS_SITE"],
    ["cross-origin read", get("/gate/v1/proposals", { origin: "https://evil.example" }), "CROSS_ORIGIN"],
    ["DNS rebinding host", get("/gate/v1/proposals", { host: "evil.example:5173" }), "HOST_NOT_LOCAL"],
    ["LAN address", get("/gate/v1/proposals", { host: "192.168.1.20:5173" }), "HOST_NOT_LOCAL"],
    ["all interfaces", get("/gate/v1/proposals", { host: "0.0.0.0:5173" }), "HOST_NOT_LOCAL"],
    ["loopback lookalike", get("/gate/v1/proposals", { host: "127.0.0.1.evil.example" }), "HOST_NOT_LOCAL"],
    ["no host", get("/gate/v1/proposals", { host: undefined }), "HOST_NOT_LOCAL"],
    ["host with a path", get("/gate/v1/proposals", { host: "127.0.0.1:5173/x" }), "HOST_NOT_LOCAL"],
    ["form post without the console header", post("/gate/v1/approvals", { "x-atp-console": undefined }), "MISSING_CONSOLE_HEADER"],
    ["wrong console header value", post("/gate/v1/approvals", { "x-atp-console": "true" }), "MISSING_CONSOLE_HEADER"],
    ["form-encoded body", post("/gate/v1/approvals", { "content-type": "application/x-www-form-urlencoded" }), "UNSUPPORTED_MEDIA_TYPE"],
    ["text/plain body", post("/gate/v1/executions", { "content-type": "text/plain" }), "UNSUPPORTED_MEDIA_TYPE"],
    ["no content type", post("/agent/v1/intents", { "content-type": undefined }), "UNSUPPORTED_MEDIA_TYPE"],
  ])("%s", (_name, facts, expected) => {
    expect(code(facts)).toBe(expected);
  });

  it("accepts the console's own requests from either loopback name", () => {
    for (const host of ["127.0.0.1:5173", "localhost:5173", "[::1]:5173", "LOCALHOST:5173"]) {
      expect(code(post("/gate/v1/approvals", { host, origin: `http://${host}`, "sec-fetch-site": "same-origin" }))).toBe(
        "ALLOW gate /v1/approvals",
      );
    }
    expect(code(get("/gate/v1/proposals", { "sec-fetch-site": "none" }))).toBe("ALLOW gate /v1/proposals");
    expect(code(post("/gate/v1/approvals", { "content-type": "application/json; charset=utf-8" }))).toBe(
      "ALLOW gate /v1/approvals",
    );
  });
});

describe("the allowlist itself", () => {
  it("is exactly this, so that adding a route is a visible decision", () => {
    const listed = Object.entries(ROUTES).flatMap(([upstream, routes]) =>
      routes.map((r) => `${upstream} ${r.method} ${r.path.source}${r.query ? "?" : ""}`),
    );
    expect(listed).toHaveLength(14);
    const writes = listed.filter((line) => line.includes(" POST "));
    expect(writes).toEqual([
      "agent POST ^\\/v1\\/intents$",
      "gate POST ^\\/v1\\/approvals$",
      "gate POST ^\\/v1\\/executions$",
      "gate POST ^\\/v1\\/kill-switch$",
    ]);
    expect(listed.join("\n")).not.toMatch(/fixture|sandbox|audit\\\/events/);
  });

  it("parses host headers strictly", () => {
    expect(hostname("127.0.0.1:5173")).toBe("127.0.0.1");
    expect(hostname("[::1]:5173")).toBe("[::1]");
    expect(hostname("localhost")).toBe("localhost");
    expect(hostname("a b")).toBeUndefined();
    expect(hostname("user@127.0.0.1")).toBeUndefined();
    expect(hostname("127.0.0.1:port")).toBeUndefined();
    expect(hostname(undefined)).toBeUndefined();
  });
});
