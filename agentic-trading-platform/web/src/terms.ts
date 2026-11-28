/**
 * The terms hash, recomputed in the browser.
 *
 * Before the owner can approve, the console derives the hash from the terms
 * it is about to display and compares it with the hash the gate reported.
 * The approval request then carries the locally derived hash. So what the
 * owner approves is what is on the screen: a response whose displayed fields
 * and hash disagree cannot be approved from here.
 *
 * This is the third implementation of `atp-india.terms.v1`, after
 * `gate/internal/contract/hash.go` and `src/atp_india/domain/hashing.py`. All
 * three are tested against `fixtures/contracts/terms_hash_vectors.json`.
 */

import type { OrderProposal } from "./types";

export const TERMS_DOMAIN = "atp-india.terms.v1";

export class TermsError extends Error {}

const RFC3339 = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:\d{2})$/;

/** Whole milliseconds since the epoch, truncating any finer fraction. */
export function unixMillis(text: unknown): number {
  if (typeof text !== "string") throw new TermsError("a timestamp is missing");
  const m = RFC3339.exec(text);
  if (!m) throw new TermsError(`not an RFC 3339 timestamp: ${text.slice(0, 40)}`);
  const [, year, month, day, hour, minute, second, fraction = "", zone = "Z"] = m;
  const numbers = [year, month, day, hour, minute, second].map(Number) as [number, number, number, number, number, number];
  const base = Date.UTC(numbers[0], numbers[1] - 1, numbers[2], numbers[3], numbers[4], numbers[5]);
  const check = new Date(base);
  if (
    Number.isNaN(base) ||
    check.getUTCFullYear() !== numbers[0] ||
    check.getUTCMonth() !== numbers[1] - 1 ||
    check.getUTCDate() !== numbers[2] ||
    numbers[3] > 23 ||
    numbers[4] > 59 ||
    numbers[5] > 59
  ) {
    throw new TermsError(`not a real date and time: ${text}`);
  }
  const millis = Number((fraction + "000").slice(0, 3));
  let offsetMinutes = 0;
  if (zone !== "Z") {
    const sign = zone.startsWith("-") ? -1 : 1;
    offsetMinutes = sign * (Number(zone.slice(1, 3)) * 60 + Number(zone.slice(4, 6)));
  }
  return base + millis - offsetMinutes * 60_000;
}

function text(value: unknown, field: string): string {
  if (typeof value !== "string" || value === "" || /[\n\r]/.test(value)) {
    throw new TermsError(`${field} is missing or malformed`);
  }
  return value;
}

function integer(value: unknown, field: string): string {
  // A number beyond 2^53 has already lost digits by the time JSON.parse returns it.
  if (typeof value !== "number" || !Number.isSafeInteger(value)) {
    throw new TermsError(`${field} is not an integer this console can represent exactly`);
  }
  return String(value);
}

function optional(value: unknown, field: string, kind: "text" | "integer"): string {
  if (value === null) return "none";
  return kind === "text" ? text(value, field) : integer(value, field);
}

/** Newline-separated `key=value` pairs in the fixed order of the contract. */
export function termsCanonical(p: OrderProposal): string {
  const i = p.instrument ?? ({} as OrderProposal["instrument"]);
  const q = p.reference_quote ?? ({} as OrderProposal["reference_quote"]);
  return [
    TERMS_DOMAIN,
    `proposal_id=${text(p.proposal_id, "proposal_id")}`,
    `intent_id=${text(p.intent_id, "intent_id")}`,
    `account_id=${text(p.account_id, "account_id")}`,
    `principal_id=${text(p.principal_id, "principal_id")}`,
    `agent_id=${text(p.agent_id, "agent_id")}`,
    `mode=${text(p.mode, "mode")}`,
    `instrument_key=${text(i.instrument_key, "instrument_key")}`,
    `exchange=${text(i.exchange, "exchange")}`,
    `segment=${text(i.segment, "segment")}`,
    `symbol=${text(i.symbol, "symbol")}`,
    `isin=${optional(i.isin, "isin", "text")}`,
    `lot_size=${integer(i.lot_size, "lot_size")}`,
    `tick_size_paise=${integer(i.tick_size_paise, "tick_size_paise")}`,
    `side=${text(p.side, "side")}`,
    `product=${text(p.product, "product")}`,
    `order_type=${text(p.order_type, "order_type")}`,
    `validity=${text(p.validity, "validity")}`,
    `quantity=${integer(p.quantity, "quantity")}`,
    `limit_price_paise=${optional(p.limit_price_paise, "limit_price_paise", "integer")}`,
    `notional_paise=${integer(p.notional_paise, "notional_paise")}`,
    `reference_ltp_paise=${integer(q.ltp_paise, "reference_ltp_paise")}`,
    `reference_quote_ts_ms=${unixMillis(q.exchange_ts)}`,
    `evidence_digest=${text(p.evidence_digest, "evidence_digest")}`,
    `supersedes=${optional(p.supersedes, "supersedes", "text")}`,
    `expires_at_ms=${unixMillis(p.expires_at)}`,
  ].join("\n");
}

export async function sha256Hex(input: string): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) throw new TermsError("this browser cannot compute SHA-256 here (a secure context is required)");
  const bytes = new Uint8Array(await subtle.digest("SHA-256", new TextEncoder().encode(input)));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export async function computeTermsHash(p: OrderProposal): Promise<string> {
  return `sha256:${await sha256Hex(termsCanonical(p))}`;
}

export type Verification =
  | { state: "verified"; hash: string }
  | { state: "mismatch"; computed: string; reported: string }
  | { state: "error"; message: string };

/** Compare the hash of the displayed terms with the hash the gate reported. */
export async function verifyTerms(p: OrderProposal): Promise<Verification> {
  try {
    const computed = await computeTermsHash(p);
    return computed === p.terms_hash
      ? { state: "verified", hash: computed }
      : { state: "mismatch", computed, reported: String(p.terms_hash) };
  } catch (error) {
    return { state: "error", message: error instanceof Error ? error.message : "the terms could not be hashed" };
  }
}
