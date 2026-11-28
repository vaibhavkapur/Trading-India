import http, { type IncomingMessage, type Server } from "node:http";
import type { AddressInfo } from "node:net";

import { afterAll, beforeAll, beforeEach, describe, expect, it } from "vitest";

import { createProxy, DEV_API_TOKEN, DEV_APPROVER_TOKEN, loadProxyConfig, MAX_BODY_BYTES } from "./proxy";

// Stand-ins for the two services, each recording exactly what reached it.
interface Seen {
  method: string;
  url: string;
  headers: IncomingMessage["headers"];
  body: string;
}

const AGENT_TOKEN = "proxy-test-api-token";
const APPROVER_TOKEN = "proxy-test-approver-token";

let agent: Server;
let gate: Server;
let proxy: Server;
let base: string;
const seen: { agent: Seen[]; gate: Seen[] } = { agent: [], gate: [] };

function upstream(log: Seen[]): Server {
  return http.createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on("data", (c: Buffer) => chunks.push(c));
    req.on("end", () => {
      log.push({ method: req.method ?? "", url: req.url ?? "", headers: req.headers, body: Buffer.concat(chunks).toString() });
      if (req.url === "/v1/executions") {
        res.writeHead(409, { "Content-Type": "application/json", "Set-Cookie": "session=synthetic", "X-Internal": "1" });
        res.end(JSON.stringify({ error: { code: "APPROVAL_CONSUMED", message: "already used", details: { execution_id: "exe_1" } } }));
        return;
      }
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true, path: req.url }));
    });
  });
}

function listen(server: Server): Promise<number> {
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve((server.address() as AddressInfo).port)));
}

function close(server: Server): Promise<void> {
  return new Promise((resolve) => server.close(() => resolve()));
}

beforeAll(async () => {
  agent = upstream(seen.agent);
  gate = upstream(seen.gate);
  const [agentPort, gatePort] = await Promise.all([listen(agent), listen(gate)]);
  const config = loadProxyConfig({
    ATP_API_URL: `http://127.0.0.1:${agentPort}`,
    ATP_GATE_URL: `http://127.0.0.1:${gatePort}`,
    ATP_API_TOKEN: AGENT_TOKEN,
    GATE_APPROVER_TOKEN: APPROVER_TOKEN,
  });
  const middleware = createProxy(config);
  proxy = http.createServer((req, res) =>
    middleware(req, res, () => {
      res.writeHead(200, { "Content-Type": "text/plain" });
      res.end("page");
    }),
  );
  base = `http://127.0.0.1:${await listen(proxy)}`;
});

afterAll(async () => {
  await Promise.all([close(agent), close(gate), close(proxy)]);
});

beforeEach(() => {
  seen.agent.length = 0;
  seen.gate.length = 0;
});

const JSON_POST = { "Content-Type": "application/json", "X-ATP-Console": "1" };

describe("forwarding", () => {
  it("adds the approver credential for the gate and the API credential for the agent", async () => {
    const approval = await fetch(`${base}/gate/v1/approvals`, {
      method: "POST",
      headers: JSON_POST,
      body: JSON.stringify({ proposal_id: "prop-1", terms_hash: "sha256:x", decision: "APPROVE" }),
    });
    expect(approval.status).toBe(200);
    expect(seen.gate).toHaveLength(1);
    expect(seen.gate[0]!.headers.authorization).toBe(`Bearer ${APPROVER_TOKEN}`);
    expect(seen.gate[0]!.url).toBe("/v1/approvals");
    expect(JSON.parse(seen.gate[0]!.body)).toEqual({ proposal_id: "prop-1", terms_hash: "sha256:x", decision: "APPROVE" });

    const intent = await fetch(`${base}/agent/v1/intents`, { method: "POST", headers: JSON_POST, body: '{"text":"Buy 10"}' });
    expect(intent.status).toBe(200);
    expect(seen.agent).toHaveLength(1);
    expect(seen.agent[0]!.headers.authorization).toBe(`Bearer ${AGENT_TOKEN}`);
    // The agent never receives the owner's credential.
    expect(JSON.stringify(seen.agent)).not.toContain(APPROVER_TOKEN);
  });

  it("forwards nothing from the browser except method, path and body", async () => {
    await fetch(`${base}/gate/v1/proposals`, {
      headers: { Authorization: "Bearer browser-supplied-test-value", Cookie: "a=b", "X-Forwarded-For": "10.0.0.1", "X-Custom": "1" },
    });
    const headers = seen.gate[0]!.headers;
    expect(headers.authorization).toBe(`Bearer ${APPROVER_TOKEN}`);
    expect(headers.cookie).toBeUndefined();
    expect(headers["x-forwarded-for"]).toBeUndefined();
    expect(headers["x-custom"]).toBeUndefined();
    expect(headers["x-atp-console"]).toBeUndefined();
  });

  it("passes the upstream status and error body through, and nothing else", async () => {
    const response = await fetch(`${base}/gate/v1/executions`, { method: "POST", headers: JSON_POST, body: "{}" });
    expect(response.status).toBe(409);
    expect((await response.json()).error.code).toBe("APPROVAL_CONSUMED");
    expect(response.headers.get("set-cookie")).toBeNull();
    expect(response.headers.get("x-internal")).toBeNull();
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(response.headers.get("x-content-type-options")).toBe("nosniff");
    expect(response.headers.get("access-control-allow-origin")).toBeNull();
  });

  it("keeps the query string only where the allowlist expects one", async () => {
    const ok = await fetch(`${base}/gate/v1/audit/reconstruct?proposal_id=prop-1`);
    expect(ok.status).toBe(200);
    expect(seen.gate[0]!.url).toBe("/v1/audit/reconstruct?proposal_id=prop-1");
  });

  it("serves everything else as the dev server would", async () => {
    const page = await fetch(`${base}/index.html`);
    expect(await page.text()).toBe("page");
    expect(seen.gate).toHaveLength(0);
  });
});

describe("refusals never reach a service", () => {
  it.each([
    ["a fixture reset", "/gate/fixture/v1/reset", { method: "POST", headers: JSON_POST, body: "{}" }, 404, "ROUTE_NOT_ALLOWED"],
    ["registering a proposal", "/gate/v1/proposals", { method: "POST", headers: JSON_POST, body: "{}" }, 404, "ROUTE_NOT_ALLOWED"],
    ["an approval from another origin", "/gate/v1/approvals", { method: "POST", headers: { ...JSON_POST, Origin: "https://evil.example" }, body: "{}" }, 403, "CROSS_ORIGIN"],
    ["a form-style approval", "/gate/v1/approvals", { method: "POST", headers: { "Content-Type": "text/plain" }, body: "{}" }, 403, "MISSING_CONSOLE_HEADER"],
  ] as [string, string, RequestInit, number, string][])("%s", async (_name, path, init, status, code) => {
    const response = await fetch(`${base}${path}`, init);
    expect(response.status).toBe(status);
    const body = await response.json();
    expect(body.error.code).toBe(code);
    expect(body.error.details.source).toBe("console-proxy");
    expect(seen.gate).toHaveLength(0);
    expect(seen.agent).toHaveLength(0);
    // A refusal says nothing about the credential it protects.
    expect(JSON.stringify(body)).not.toContain(APPROVER_TOKEN);
  });

  it.each(["/gate/v1/proposals/../approvals", "/gate/v1/proposals/%2e%2e/approvals", "/gate//v1/approvals", "/gate/v1/proposals/a%2Fb"])(
    "refuses the raw path %s",
    async (path) => {
      // fetch() would normalise these before sending; a raw client does not.
      const { port } = proxy.address() as AddressInfo;
      const status = await new Promise<number>((resolve, reject) => {
        const request = http.request({ host: "127.0.0.1", port, path, method: "GET" }, (response) => {
          response.resume();
          response.on("end", () => resolve(response.statusCode ?? 0));
        });
        request.on("error", reject);
        request.end();
      });
      expect(status).toBe(400);
      expect(seen.gate).toHaveLength(0);
    },
  );

  it("refuses an oversized body", async () => {
    const response = await fetch(`${base}/agent/v1/intents`, {
      method: "POST",
      headers: JSON_POST,
      body: JSON.stringify({ text: "x".repeat(MAX_BODY_BYTES + 1) }),
    });
    expect(response.status).toBe(413);
    expect(seen.agent).toHaveLength(0);
  });

  it("reports an unreachable service as such, and tells the owner to check before retrying", async () => {
    const dead = createProxy(
      loadProxyConfig({ ATP_GATE_URL: "http://127.0.0.1:9", ATP_API_TOKEN: AGENT_TOKEN, GATE_APPROVER_TOKEN: APPROVER_TOKEN }),
    );
    const server = http.createServer((req, res) => dead(req, res, () => res.end()));
    const port = await listen(server);
    try {
      const response = await fetch(`http://127.0.0.1:${port}/gate/v1/executions`, { method: "POST", headers: JSON_POST, body: "{}" });
      expect(response.status).toBe(502);
      const body = await response.json();
      expect(body.error.code).toBe("UPSTREAM_UNAVAILABLE");
      expect(body.error.message).toContain("check its status before trying again");
    } finally {
      await close(server);
    }
  });
});

describe("configuration", () => {
  it("defaults to the services' loopback addresses and public dev placeholders", () => {
    const config = loadProxyConfig({});
    expect(config.agentUrl.origin).toBe("http://127.0.0.1:8000");
    expect(config.gateUrl.origin).toBe("http://127.0.0.1:8080");
    expect(config.agentToken).toBe(DEV_API_TOKEN);
    expect(config.approverToken).toBe(DEV_APPROVER_TOKEN);
  });

  it.each([
    [{ ATP_GATE_URL: "https://gate.example.com" }, /on this machine/],
    [{ ATP_GATE_URL: "http://192.168.1.20:8080" }, /on this machine/],
    [{ ATP_API_URL: "http://agent.internal:8000" }, /on this machine/],
    [{ ATP_GATE_URL: "http://user:pw@127.0.0.1:8080" }, /bare origin/], // pragma: allowlist secret
    [{ ATP_GATE_URL: "http://127.0.0.1:8080/v1" }, /bare origin/],
    [{ ATP_GATE_URL: "http://127.0.0.1:8080?x=1" }, /bare origin/],
    [{ ATP_GATE_URL: "not a url" }, /not a URL/],
    [{ GATE_APPROVER_TOKEN: "short" }, /at least 12/],
    [{ ATP_API_TOKEN: "" }, /at least 12/],
    [{ TRADING_MODE: "live" }, /only runs in fixture mode/],
    [{ TRADING_MODE: "paper" }, /only runs in fixture mode/],
  ])("refuses %j", (env, message) => {
    expect(() => loadProxyConfig(env)).toThrow(message);
  });
});
