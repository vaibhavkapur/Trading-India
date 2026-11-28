import { describe, expect, it } from "vitest";

import { formatInr, formatIst, shortHash } from "./format";

describe("formatInr", () => {
  it.each([
    [0, "₹0.00"],
    [5, "₹0.05"],
    [100, "₹1.00"],
    [99999, "₹999.99"],
    [100000, "₹1,000.00"],
    [245050, "₹2,450.50"],
    [2450500, "₹24,505.00"],
    [24505000, "₹2,45,050.00"],
    [1000000000, "₹1,00,00,000.00"],
    [123456789012, "₹1,23,45,67,890.12"],
    [-2909, "-₹29.09"],
  ])("%d paise -> %s", (paise, expected) => {
    expect(formatInr(paise)).toBe(expected);
  });

  it("matches the amounts the services print for the same paise", () => {
    // From the agent's summary of a real proposal (web/src/testdata/outcome-proposed.json).
    expect(formatInr(245050)).toBe("₹2,450.50");
    expect(formatInr(2450500)).toBe("₹24,505.00");
    expect(formatInr(2909)).toBe("₹29.09");
  });

  it("says so when a value is unknown or cannot be shown exactly, instead of showing zero", () => {
    expect(formatInr(null)).toBe("unknown");
    expect(formatInr(undefined)).toBe("unknown");
    expect(formatInr(10.5)).toBe("not representable");
    expect(formatInr(2 ** 60)).toBe("not representable");
    expect(formatInr(Number.NaN)).toBe("not representable");
  });
});

describe("formatIst", () => {
  it("shows UTC timestamps in India Standard Time", () => {
    expect(formatIst("2026-11-27T05:05:00.000Z")).toBe("27 Nov 2026, 10:35:00 IST");
    expect(formatIst("2026-11-27T18:30:00Z")).toBe("28 Nov 2026, 00:00:00 IST");
    expect(formatIst("2026-11-27T03:45:00Z")).toBe("27 Nov 2026, 09:15:00 IST");
  });

  it("does not invent a time", () => {
    expect(formatIst(null)).toBe("unknown");
    expect(formatIst("")).toBe("unknown");
    expect(formatIst("soon")).toBe("invalid time");
  });
});

describe("shortHash", () => {
  it("keeps both ends", () => {
    const hash = `sha256:${"ab12".repeat(16)}`;
    expect(shortHash(hash)).toBe("sha256:ab12ab12ab12…12ab12");
    expect(shortHash("short")).toBe("short");
  });
});
