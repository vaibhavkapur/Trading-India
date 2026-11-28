/**
 * The console's local proxy: forwards a fixed set of requests to the agent
 * API and the policy gate, adding the credential for each.
 *
 * The credentials live in this Node process (from environment variables) and
 * are never sent to the browser or written to a log. Nothing the browser
 * sends is forwarded except the method, the allowlisted path and the JSON
 * body: no cookies, no Authorization header, no other headers.
 *
 * This is a local development tool. It refuses to point at anything that is
 * not on this machine.
 */

import http, { type IncomingMessage, type ServerResponse } from "node:http";

import { judge, type Upstream } from "./guard.ts";

export const MAX_BODY_BYTES = 64 * 1024;
const UPSTREAM_TIMEOUT_MS = 10_000;

// Public placeholders, identical to the services' own loopback-only defaults.
export const DEV_API_TOKEN = "dev-api-token"; // pragma: allowlist secret
export const DEV_APPROVER_TOKEN = "dev-approver-token"; // pragma: allowlist secret

export interface ProxyConfig {
  agentUrl: URL;
  gateUrl: URL;
  agentToken: string;
  approverToken: string;
}

type Env = Record<string, string | undefined>;

function loopbackUrl(name: string, value: string): URL {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error(`${name} is not a URL`);
  }
  const host = url.hostname.toLowerCase();
  if (url.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(host)) {
    throw new Error(`${name} must be an http URL on this machine; the console proxy is a local tool`);
  }
  if (url.username || url.password || url.search || url.hash || (url.pathname !== "/" && url.pathname !== "")) {
    throw new Error(`${name} must be a bare origin such as http://127.0.0.1:8080`);
  }
  return url;
}

export function loadProxyConfig(env: Env): ProxyConfig {
  const mode = env.TRADING_MODE ?? "fixture";
  if (mode !== "fixture") {
    throw new Error(`TRADING_MODE=${mode} is not supported; this console only runs in fixture mode`);
  }
  const agentToken = env.ATP_API_TOKEN ?? DEV_API_TOKEN;
  const approverToken = env.GATE_APPROVER_TOKEN ?? DEV_APPROVER_TOKEN;
  if (agentToken.length < 12 || approverToken.length < 12) {
    throw new Error("ATP_API_TOKEN and GATE_APPROVER_TOKEN must be at least 12 characters");
  }
  return {
    agentUrl: loopbackUrl("ATP_API_URL", env.ATP_API_URL ?? "http://127.0.0.1:8000"),
    gateUrl: loopbackUrl("ATP_GATE_URL", env.ATP_GATE_URL ?? "http://127.0.0.1:8080"),
    agentToken,
    approverToken,
  };
}

function send(res: ServerResponse, status: number, body: string, contentType = "application/json; charset=utf-8"): void {
  res.statusCode = status;
  res.setHeader("Content-Type", contentType);
  res.setHeader("Cache-Control", "no-store");
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.end(body);
}

function sendError(res: ServerResponse, status: number, code: string, message: string): void {
  send(res, status, JSON.stringify({ error: { code, message, details: { source: "console-proxy" } } }));
}

function readBody(req: IncomingMessage): Promise<Buffer | "too-large"> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let size = 0;
    let done = false;
    req.on("data", (chunk: Buffer) => {
      if (done) return;
      size += chunk.length;
      if (size > MAX_BODY_BYTES) {
        done = true;
        resolve("too-large");
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      if (!done) resolve(Buffer.concat(chunks));
    });
    req.on("error", reject);
  });
}

function forward(
  target: URL,
  token: string,
  method: string,
  path: string,
  body: Buffer | undefined,
): Promise<{ status: number; contentType: string; body: Buffer }> {
  return new Promise((resolve, reject) => {
    const headers: Record<string, string> = { Accept: "application/json", Authorization: `Bearer ${token}` };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      headers["Content-Length"] = String(body.length);
    }
    const upstream = http.request(
      { host: target.hostname.replace(/^\[|\]$/g, ""), port: target.port || 80, method, path, headers, timeout: UPSTREAM_TIMEOUT_MS },
      (response) => {
        const chunks: Buffer[] = [];
        response.on("data", (chunk: Buffer) => chunks.push(chunk));
        response.on("end", () =>
          resolve({
            status: response.statusCode ?? 502,
            contentType: response.headers["content-type"] ?? "application/json; charset=utf-8",
            body: Buffer.concat(chunks),
          }),
        );
        response.on("error", reject);
      },
    );
    upstream.on("timeout", () => upstream.destroy(new Error("timeout")));
    upstream.on("error", reject);
    upstream.end(body);
  });
}

export type Middleware = (req: IncomingMessage, res: ServerResponse, next: () => void) => void;

export function createProxy(config: ProxyConfig): Middleware {
  const targets: Record<Upstream, { url: URL; token: string }> = {
    agent: { url: config.agentUrl, token: config.agentToken },
    gate: { url: config.gateUrl, token: config.approverToken },
  };

  return (req, res, next) => {
    const verdict = judge({ method: req.method, url: req.url, headers: req.headers });
    if (verdict === null) {
      next();
      return;
    }
    if (!verdict.allow) {
      req.resume();
      sendError(res, verdict.status, verdict.code, verdict.message);
      return;
    }
    const target = targets[verdict.upstream];
    const method = (req.method ?? "GET").toUpperCase();
    void (async () => {
      let body: Buffer | undefined;
      if (method === "POST") {
        const read = await readBody(req);
        if (read === "too-large") {
          sendError(res, 413, "PAYLOAD_TOO_LARGE", "the request body is too large");
          return;
        }
        body = read;
      }
      try {
        const answer = await forward(target.url, target.token, method, verdict.path, body);
        send(res, answer.status, answer.body.toString("utf8"), answer.contentType);
      } catch (error) {
        const timedOut = error instanceof Error && error.message === "timeout";
        // An approval or execution whose answer never arrived may still have
        // taken effect. Say so; never retry it here.
        sendError(
          res,
          timedOut ? 504 : 502,
          timedOut ? "UPSTREAM_TIMEOUT" : "UPSTREAM_UNAVAILABLE",
          `the ${verdict.upstream} service did not answer; if this was an approval or an execution, check its status before trying again`,
        );
      }
    })().catch(() => {
      if (!res.headersSent) sendError(res, 500, "PROXY_ERROR", "the console proxy failed");
    });
  };
}
