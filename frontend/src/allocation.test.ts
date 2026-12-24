import { describe, expect, it } from "vitest";

import { allocationRows } from "./allocation";

const sectors = [
  { label: "Technology", pct: 60 },
  { label: "Consumer Defensive", pct: 40 },
];

describe("allocationRows (the Dashboard's Allocation panel, review F10)", () => {
  it("is by theme when themes exist, with the part in no theme as its own row", () => {
    const out = allocationRows({
      themes: [
        { id: 1, name: "Big tech", color: 0, pct: 55 },
        { id: 2, name: "Defensive", color: 1, pct: 25 },
      ],
      unthemed_pct: 20,
      sectors,
    });
    expect(out.by).toBe("theme");
    expect(out.rows.map((r) => [r.label, r.pct])).toEqual([
      ["Big tech", 55],
      ["Defensive", 25],
      ["No theme", 20],
    ]);
  });

  it("leaves out an empty no-theme row", () => {
    const out = allocationRows({
      themes: [{ id: 1, name: "Big tech", color: 0, pct: 100 }],
      unthemed_pct: 0,
      sectors,
    });
    expect(out.rows).toHaveLength(1);
  });

  it("falls back to sectors when there are no themes", () => {
    const out = allocationRows({ themes: [], unthemed_pct: 0, sectors });
    expect(out.by).toBe("sector");
    expect(out.rows.map((r) => r.label)).toEqual(["Technology", "Consumer Defensive"]);
  });

  it("has nothing to show without any holding", () => {
    expect(allocationRows({ themes: [], unthemed_pct: 0, sectors: [] }).rows).toEqual([]);
  });
});
