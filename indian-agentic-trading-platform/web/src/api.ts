// Thin client for the BFF. Every write carries the CSRF token and, where the API requires it, a fresh idempotency key.
export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public detail?: unknown, public result?: unknown) {
    super(message);
  }
}

let csrf = "";
export const setCsrf = (t: string) => { csrf = t; sessionStorage.setItem("iatp_csrf", t); };
export const loadCsrf = () => { csrf = sessionStorage.getItem("iatp_csrf") || ""; return csrf; };

export const newKey = () => {
  const b = new Uint8Array(12);
  crypto.getRandomValues(b);
  return "ui-" + Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
};

async function request<T>(method: string, path: string, body?: unknown, idempotencyKey?: string): Promise<T> {
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["X-CSRF-Token"] = csrf;
  if (idempotencyKey) headers["Idempotency-Key"] = idempotencyKey;
  const resp = await fetch("/api/v1" + path, { method, headers, credentials: "same-origin", body: body === undefined ? undefined : JSON.stringify(body) });
  const text = await resp.text();
  let data: any = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* non-JSON error body */ }
  if (!resp.ok || (data && data.error)) {
    const e = data?.error || {};
    throw new ApiError(resp.status, e.code || "HTTP_" + resp.status, e.message || resp.statusText, e.detail, data?.result);
  }
  return data as T;
}

export const api = {
  get: <T = any>(path: string) => request<T>("GET", path),
  post: <T = any>(path: string, body?: unknown, key?: string) => request<T>("POST", path, body ?? {}, key),
  del: <T = any>(path: string) => request<T>("DELETE", path),
};
