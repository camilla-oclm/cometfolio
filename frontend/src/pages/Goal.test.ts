import { describe, expect, it } from "vitest";

import { inForceIndex, paceLabel, proRatedNote, projectionCaption, spansTwoYears, trackAxisLabel } from "./Goal";

// A schedule that steps up: 200 so far, 310 from tomorrow, 420 from next October.
const schedule = [
  { from: "2026-03-01", monthly: 200 },
  { from: "2026-09-11", monthly: 310 },
  { from: "2027-10-01", monthly: 420 },
];

describe("projectionCaption", () => {
  it("names the amount of the first projected month, not today's", () => {
    // Today Sep 10: the curves start in October, at the 310 that begins tomorrow.
    const text = projectionCaption(
      { schedule, assumed_monthly_contribution: 200, plan_source: "monthly" },
      "2026-09-10",
    );
    expect(text).toMatch(/^Compounding .*310\.00\/month \(the plan\)/);
    expect(text).toContain("420.00/month from");
    expect(text).not.toContain("200.00");
  });
  it("keeps the date-mode label when the in-force amount is the one compounded", () => {
    const text = projectionCaption(
      { schedule: [{ from: "2026-03-01", monthly: 640.5 }], assumed_monthly_contribution: 640.5, plan_source: "target_date" },
      "2026-09-10",
    );
    expect(text).toContain("640.50/month (what the target date needs)");
  });
  it("falls back to the observed pace without a schedule", () => {
    const text = projectionCaption({ schedule: null, assumed_monthly_contribution: 321, plan_source: "observed" }, "2026-09-10");
    expect(text).toContain("321.00/month (your observed pace");
  });
});

describe("proRatedNote", () => {
  it("spells out a change inside the month", () => {
    const note = proRatedNote(schedule, "2026-09-10");
    expect(note).toContain("pro-rated by days");
    expect(note).toMatch(/200\.00 until .*10/);
    expect(note).toMatch(/then .*310\.00 from .*11/);
  });
  it("is silent when nothing changes this month, and for the plan's own start month", () => {
    expect(proRatedNote(schedule, "2026-10-15")).toBe("");
    expect(proRatedNote([{ from: "2026-09-04", monthly: 200 }], "2026-09-10")).toBe("");
    expect(proRatedNote(null, "2026-09-10")).toBe("");
  });
});

describe("paceLabel", () => {
  it("says the ratio when the pace is relative to the plan, the average otherwise", () => {
    expect(paceLabel(780, 1.04)).toBe(" at your pace (104% of plan)");
    expect(paceLabel(520.69, null)).toMatch(/^ at your average pace \(.*520\.69\/month\)$/);
    expect(paceLabel(null, 1.04)).toBe("");
  });
});

describe("inForceIndex", () => {
  it("picks the latest step that has begun, in any row order", () => {
    const rows = [{ from: "2027-10-01" }, { from: "2026-03-01" }, { from: "2026-09-11" }];
    expect(inForceIndex(rows, "2026-09-10")).toBe(1);
    expect(inForceIndex(rows, "2026-09-11")).toBe(2);
    expect(inForceIndex([{ from: "" }, { from: "2026-12-01" }], "2026-09-10")).toBe(-1);
  });
});

describe("the track chart's axis (review C9)", () => {
  it("shows the year when the axis spans two years, and only then", () => {
    expect(spansTwoYears(["2025-12-20", "2026-01-05"])).toBe(true);
    expect(spansTwoYears(["2026-01-05", "2026-11-14"])).toBe(false);
    expect(trackAxisLabel("2026-01-05", true)).toContain("2026");
    expect(trackAxisLabel("2026-01-05", false)).not.toContain("2026");
  });
});
