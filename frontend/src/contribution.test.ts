import { describe, expect, it } from "vitest";

import type { ContributionReport } from "./api/client";
import { cutoff } from "./chartWindow";
import { nothingMoved, topMovers, windowLabel } from "./contribution";

const row = (ticker: string, contribution_pp: number) => ({ ticker, contribution_pp });

describe("topMovers", () => {
  it("keeps the five biggest gains and the five biggest losses", () => {
    const rows = [
      ...[8, 7, 6, 5, 4, 3, 2].map((v, i) => row(`G${i}`, v)),
      ...[-1, -2, -3, -4, -5, -6, -7].map((v, i) => row(`L${i}`, v)),
    ];
    const m = topMovers(rows);
    expect(m.gains.map((r) => r.ticker)).toEqual(["G0", "G1", "G2", "G3", "G4"]);
    expect(m.losses.map((r) => r.ticker)).toEqual(["L6", "L5", "L4", "L3", "L2"]);
    // The two gains and two losses not shown still add up with the rest.
    expect(m.otherCount).toBe(4);
    expect(m.otherPp).toBe(3 + 2 - 1 - 2);
  });

  it("shows fewer when fewer moved, and a zero move is in neither list", () => {
    const m = topMovers([row("A", 1.2), row("B", 0), row("C", -0.4)]);
    expect(m.gains).toHaveLength(1);
    expect(m.losses).toHaveLength(1);
    expect(m.otherCount).toBe(0);
  });

  it("does not rely on the server's order", () => {
    const m = topMovers([row("A", 1), row("B", 3), row("C", 2)]);
    expect(m.gains.map((r) => r.ticker)).toEqual(["B", "C", "A"]);
  });
});

describe("nothingMoved / windowLabel", () => {
  const base: ContributionReport = {
    base_currency: "USD", anchor: "2026-01-05", as_of: "2026-01-08",
    twr_pct: 0, sum_pp: 0, contributions: [], unpriced: [],
  };
  it("flags an empty period and an unmeasurable one", () => {
    expect(nothingMoved(base)).toBe(true);
    expect(nothingMoved({ ...base, twr_pct: null })).toBe(true);
    expect(nothingMoved({ ...base, contributions: [row("A", 1)] })).toBe(false);
  });
  it("writes the range in plain words, empty without dates", () => {
    expect(windowLabel("2026-01-05", "2026-01-08")).toMatch(/5 Jan.*8 Jan/);
    expect(windowLabel(null, null)).toBe("");
  });
});

describe("the window the panel asks for", () => {
  it("is the chart's cutoff, and none for All", () => {
    expect(cutoff(null)).toBeNull();
    expect(cutoff(30)).toMatch(/^\d{4}-\d{2}-\d{2}$/);
  });
});
