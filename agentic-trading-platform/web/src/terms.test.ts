import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { computeTermsHash, termsCanonical, TERMS_DOMAIN, TermsError, unixMillis, verifyTerms } from "./terms";
import type { OrderProposal } from "./types";

interface Vector {
  name: string;
  proposal: OrderProposal;
  canonical: string;
  terms_hash: string;
}

// The same file the Go tests generate and the Python tests re-derive.
const vectorsPath = fileURLToPath(new URL("../../fixtures/contracts/terms_hash_vectors.json", import.meta.url));
const file = JSON.parse(readFileSync(vectorsPath, "utf8")) as { domain: string; vectors: Vector[] };
const base = file.vectors[0]!.proposal;

describe("terms hash vectors shared with Go and Python", () => {
  it("has the vectors this test expects", () => {
    expect(file.domain).toBe(TERMS_DOMAIN);
    expect(file.vectors.length).toBeGreaterThanOrEqual(8);
  });

  it.each(file.vectors.map((v) => [v.name, v] as const))("%s", async (_name, vector) => {
    expect(termsCanonical(vector.proposal)).toBe(vector.canonical);
    expect(await computeTermsHash(vector.proposal)).toBe(vector.terms_hash);
    expect(await verifyTerms(vector.proposal)).toEqual({ state: "verified", hash: vector.terms_hash });
  });
});

describe("a displayed term that differs from the hashed one is caught", () => {
  const changes: [string, (p: OrderProposal) => void][] = [
    ["quantity", (p) => (p.quantity += 1)],
    ["limit price", (p) => (p.limit_price_paise = (p.limit_price_paise ?? 0) + 5)],
    ["limit price removed", (p) => (p.limit_price_paise = null)],
    ["notional", (p) => (p.notional_paise += 1)],
    ["side", (p) => (p.side = "SELL")],
    ["product", (p) => (p.product = "MIS")],
    ["order type", (p) => (p.order_type = "MARKET")],
    ["validity", (p) => (p.validity = "IOC")],
    ["instrument key", (p) => (p.instrument.instrument_key = "BSE:MERUBANK")],
    ["exchange", (p) => (p.instrument.exchange = "BSE")],
    ["symbol", (p) => (p.instrument.symbol = "OTHER")],
    ["isin", (p) => (p.instrument.isin = "INE0SYN02016")],
    ["lot size", (p) => (p.instrument.lot_size = 2)],
    ["tick size", (p) => (p.instrument.tick_size_paise = 10)],
    ["account", (p) => (p.account_id = "PAPER-0002")],
    ["principal", (p) => (p.principal_id = "someone-else")],
    ["agent", (p) => (p.agent_id = "other-agent")],
    ["mode", (p) => (p.mode = "live")],
    ["proposal id", (p) => (p.proposal_id = "prop-other")],
    ["supersedes", (p) => (p.supersedes = "prop-earlier")],
    ["expiry", (p) => (p.expires_at = "2026-11-27T05:05:00.001Z")],
    ["evidence digest", (p) => (p.evidence_digest = `sha256:${"1".repeat(64)}`)],
    ["reference price", (p) => (p.reference_quote.ltp_paise += 5)],
    ["reference quote time", (p) => (p.reference_quote.exchange_ts = "2026-11-27T04:59:59.601Z")],
  ];

  it.each(changes)("%s", async (_name, change) => {
    const tampered = structuredClone(base);
    change(tampered);
    const result = await verifyTerms(tampered);
    expect(result.state).toBe("mismatch");
  });

  it("does not depend on display-only fields", async () => {
    const cosmetic = structuredClone(base);
    cosmetic.instrument.name = "Another Name Ltd";
    cosmetic.correlation_id = "cor-other";
    cosmetic.price_basis = "USER_LIMIT";
    cosmetic.reference_quote.bid_paise = 1;
    expect((await verifyTerms(cosmetic)).state).toBe("verified");
  });
});

describe("terms that cannot be represented exactly are refused, not approximated", () => {
  const broken: [string, (p: Record<string, unknown>) => void][] = [
    ["quantity beyond 2^53", (p) => (p.quantity = 9007199254740993)],
    ["fractional quantity", (p) => (p.quantity = 10.5)],
    ["quantity as text", (p) => (p.quantity = "10")],
    ["notional beyond 2^53", (p) => (p.notional_paise = 2 ** 60)],
    ["NaN price", (p) => (p.limit_price_paise = Number.NaN)],
    ["missing side", (p) => delete p.side],
    ["empty proposal id", (p) => (p.proposal_id = "")],
    ["line break in a field", (p) => (p.proposal_id = "prop-1\nquantity=1")],
    ["missing instrument", (p) => delete p.instrument],
    ["missing reference quote", (p) => delete p.reference_quote],
    ["unparseable expiry", (p) => (p.expires_at = "soon")],
    ["expiry without a zone", (p) => (p.expires_at = "2026-11-27T05:05:00")],
    ["impossible date", (p) => (p.expires_at = "2026-02-30T05:05:00Z")],
    ["undefined supersedes", (p) => delete p.supersedes],
  ];

  it.each(broken)("%s", async (_name, change) => {
    const proposal = structuredClone(base) as unknown as Record<string, unknown>;
    change(proposal);
    expect(() => termsCanonical(proposal as unknown as OrderProposal)).toThrow(TermsError);
    expect((await verifyTerms(proposal as unknown as OrderProposal)).state).toBe("error");
  });
});

describe("unixMillis", () => {
  it.each([
    ["1970-01-01T00:00:00Z", 0],
    ["2026-11-27T05:00:00Z", 1795755600000],
    ["2026-11-27T05:00:00.000Z", 1795755600000],
    ["2026-11-27T04:59:59.6Z", 1795755599600],
    ["2026-11-27T04:59:59.600Z", 1795755599600],
    ["2026-11-27T05:00:00.123456789Z", 1795755600123],
    ["2026-11-27T05:00:00.9999Z", 1795755600999],
    ["2026-11-27T10:30:00+05:30", 1795755600000],
    ["2026-11-26T23:30:00-05:30", 1795755600000],
  ])("%s -> %d", (text, expected) => {
    expect(unixMillis(text)).toBe(expected);
  });

  it.each(["", "2026-11-27", "2026-11-27 05:00:00Z", "2026-11-27T05:00:00", "2026-13-01T00:00:00Z", "2026-11-27T24:00:00Z", 5, null])(
    "rejects %j",
    (text) => {
      expect(() => unixMillis(text)).toThrow(TermsError);
    },
  );
});
