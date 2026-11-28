/**
 * Decides which browser requests the console's local proxy will forward.
 *
 * The proxy adds a credential to what it forwards (the owner's approver token
 * for the gate, the API token for the agent), so it must not be usable by
 * anything except this console's own pages. Three things are enforced:
 *
 *   1. Only a fixed list of method + path pairs is forwarded. Fixture
 *      administration, audit appends and proposal registration are not on it.
 *   2. The request must come from the console's own origin. A page on another
 *      site cannot make the browser send an approval through this proxy.
 *   3. State-changing requests must carry a custom header, which a cross-site
 *      form or a no-CORS fetch cannot set.
 *
 * This file has no I/O so that the rules can be tested exhaustively.
 */

export type Upstream = "agent" | "gate";

export type Verdict =
  | { allow: true; upstream: Upstream; path: string }
  | { allow: false; status: number; code: string; message: string };

export interface RequestFacts {
  method: string | undefined;
  url: string | undefined;
  headers: Record<string, string | string[] | undefined>;
}

const ID = "[A-Za-z0-9._-]{1,96}";

interface Route {
  method: "GET" | "POST";
  path: RegExp;
  /** Pattern for the query string, if this route takes one. */
  query?: RegExp;
}

export const ROUTES: Record<Upstream, Route[]> = {
  agent: [
    { method: "GET", path: /^\/healthz$/ },
    { method: "GET", path: /^\/v1\/tools$/ },
    { method: "POST", path: /^\/v1\/intents$/ },
  ],
  gate: [
    { method: "GET", path: /^\/healthz$/ },
    { method: "GET", path: /^\/v1\/time$/ },
    { method: "GET", path: /^\/v1\/policy$/ },
    { method: "GET", path: /^\/v1\/proposals$/ },
    { method: "GET", path: new RegExp(`^/v1/proposals/${ID}$`) },
    { method: "POST", path: /^\/v1\/approvals$/ },
    { method: "POST", path: /^\/v1\/executions$/ },
    { method: "GET", path: new RegExp(`^/v1/executions/${ID}$`) },
    { method: "GET", path: /^\/v1\/audit\/verify$/ },
    { method: "GET", path: /^\/v1\/audit\/reconstruct$/, query: new RegExp(`^proposal_id=${ID}$`) },
    { method: "POST", path: /^\/v1\/kill-switch$/ },
  ],
};

export const CONSOLE_HEADER = "x-atp-console";
const LOOPBACK_HOSTS = new Set(["127.0.0.1", "localhost", "[::1]"]);

function header(facts: RequestFacts, name: string): string | undefined {
  const value = facts.headers[name];
  return Array.isArray(value) ? value.join(",") : value;
}

function deny(status: number, code: string, message: string): Verdict {
  return { allow: false, status, code, message };
}

/** Host header -> hostname, or undefined if it is not a plain host[:port]. */
export function hostname(host: string | undefined): string | undefined {
  if (!host) return undefined;
  const match = /^(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+)(?::\d{1,5})?$/.exec(host);
  return match?.[1]?.toLowerCase();
}

/**
 * Returns `null` for requests that are not addressed to the proxy at all, so
 * the dev server can serve them as pages and assets.
 */
export function judge(facts: RequestFacts): Verdict | null {
  const url = facts.url ?? "";
  const prefix = url.startsWith("/agent/") ? "agent" : url.startsWith("/gate/") ? "gate" : null;
  if (prefix === null) return null;
  const upstream: Upstream = prefix;
  const rest = url.slice(prefix.length + 1);

  // Nothing that a URL parser might read differently from a regular expression.
  if (/[%\\#;]|\.\.|\/\/|[\u0000-\u0020\u007f-\uffff]/.test(rest)) {
    return deny(400, "BAD_PATH", "the path contains characters this proxy does not forward");
  }

  const host = hostname(header(facts, "host"));
  if (host === undefined || !LOOPBACK_HOSTS.has(host)) {
    return deny(403, "HOST_NOT_LOCAL", "the console proxy only answers on a loopback address");
  }
  const origin = header(facts, "origin");
  if (origin !== undefined && origin !== `http://${header(facts, "host")}`) {
    return deny(403, "CROSS_ORIGIN", "requests from another origin are not forwarded");
  }
  const method = (facts.method ?? "").toUpperCase();
  const site = header(facts, "sec-fetch-site");
  if (site !== undefined && site !== "same-origin" && !(site === "none" && method === "GET")) {
    return deny(403, "CROSS_SITE", "requests from another site are not forwarded");
  }

  const question = rest.indexOf("?");
  const path = question === -1 ? rest : rest.slice(0, question);
  const query = question === -1 ? undefined : rest.slice(question + 1);
  const route = ROUTES[upstream].find((r) => r.method === method && r.path.test(path));
  if (route === undefined) {
    return deny(404, "ROUTE_NOT_ALLOWED", "this console does not forward that method and path");
  }
  if (query !== undefined && !(route.query?.test(query) ?? false)) {
    return deny(400, "BAD_QUERY", "that query string is not forwarded");
  }
  if (method === "POST") {
    if (header(facts, CONSOLE_HEADER) !== "1") {
      return deny(403, "MISSING_CONSOLE_HEADER", "state-changing requests must come from the console itself");
    }
    const type = (header(facts, "content-type") ?? "").split(";")[0]?.trim().toLowerCase();
    if (type !== "application/json") {
      return deny(415, "UNSUPPORTED_MEDIA_TYPE", "the body must be application/json");
    }
  }
  return { allow: true, upstream, path: query === undefined ? path : `${path}?${query}` };
}
