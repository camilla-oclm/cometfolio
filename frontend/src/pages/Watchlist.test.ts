import { describe, expect, it } from "vitest";

import { parseEventDraft, parseZoneDraft, partitionHeld } from "./Watchlist";

describe("parseZoneDraft", () => {
  it("reads low-high in the ways people type it, clears on empty, refuses junk", () => {
    expect(parseZoneDraft("520-545")).toEqual([520, 545]);
    expect(parseZoneDraft(" 520 – 545 ")).toEqual([520, 545]);
    expect(parseZoneDraft("520 to 545")).toEqual([520, 545]);
    expect(parseZoneDraft("1318 1352")).toEqual([1318, 1352]);
    expect(parseZoneDraft("9,75-10.4")).toEqual([9.75, 10.4]);
    expect(parseZoneDraft("")).toBeNull();
    expect(parseZoneDraft("545-520")).toBeUndefined();
    expect(parseZoneDraft("520")).toEqual([520, 520]); // one price is a zone too
    expect(parseZoneDraft("0")).toBeUndefined();
    expect(parseZoneDraft("abc")).toBeUndefined();
  });
});

describe("parseEventDraft", () => {
  it("splits a leading ISO date from the label", () => {
    expect(parseEventDraft("2026-11-12 Q4 earnings")).toEqual({ date: "2026-11-12", label: "Q4 earnings" });
    expect(parseEventDraft("2026-11-12")).toEqual({ date: "2026-11-12", label: "" });
    expect(parseEventDraft("Q4 earnings")).toEqual({ date: null, label: "Q4 earnings" });
    expect(parseEventDraft("  ")).toEqual({ date: null, label: "" });
  });
});

describe("partitionHeld (2026-09-10)", () => {
  it("moves the names that are held now out of the watching set, case-insensitively, keeping order", () => {
    const rows = [{ ticker: "BMW.F" }, { ticker: "CSCO" }, { ticker: "ups" }];
    const { watching, held } = partitionHeld(rows, ["bmw.f", "UPS"]);
    expect(watching.map((r) => r.ticker)).toEqual(["CSCO"]);
    expect(held.map((r) => r.ticker)).toEqual(["BMW.F", "ups"]);
    expect(partitionHeld(rows, []).held).toEqual([]);
  });
});
