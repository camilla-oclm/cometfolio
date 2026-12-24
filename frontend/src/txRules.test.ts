import { describe, expect, it } from "vitest";

import {
  daysUntil,
  isOversellError,
  isVeryOldDate,
  macroTableNeedsUpdate,
  pageTitle,
} from "./txRules";

describe("isOversellError", () => {
  it("matches only the API's oversell answer", () => {
    expect(isOversellError("You hold 10 of KO on that date, but this sells 11.")).toBe(true);
    expect(isOversellError("date cannot be in the future")).toBe(false);
    expect(isOversellError("")).toBe(false);
  });
});

describe("isVeryOldDate", () => {
  it("asks only for dates more than 20 years back", () => {
    expect(isVeryOldDate("2005-11-13", "2026-11-14")).toBe(true);
    expect(isVeryOldDate("2006-11-14", "2026-11-14")).toBe(false);
    expect(isVeryOldDate("2006-11-13", "2026-11-14")).toBe(true);
    expect(isVeryOldDate("2024-05-01", "2026-11-14")).toBe(false);
  });
  it("ignores half-typed dates", () => {
    expect(isVeryOldDate("", "2026-11-14")).toBe(false);
    expect(isVeryOldDate("2005-1", "2026-11-14")).toBe(false);
  });
});

describe("macro table notice", () => {
  it("counts days and shows under 60 of them (or when past)", () => {
    expect(daysUntil("2026-12-10", "2026-11-14")).toBe(26);
    expect(macroTableNeedsUpdate("2026-12-10", "2026-11-14")).toBe(true);
    expect(macroTableNeedsUpdate("2026-12-10", "2027-01-01")).toBe(true);
    expect(macroTableNeedsUpdate("2027-12-10", "2026-11-14")).toBe(false);
    expect(macroTableNeedsUpdate("2027-01-13", "2026-11-14")).toBe(false); // 60 days: not fewer
    expect(macroTableNeedsUpdate(null, "2026-11-14")).toBe(false);
  });
});

describe("pageTitle", () => {
  it("names the page after the nav label", () => {
    expect(pageTitle("Watchlist")).toBe("Watchlist · Cometfolio");
    expect(pageTitle(undefined)).toBe("Cometfolio");
  });
});
