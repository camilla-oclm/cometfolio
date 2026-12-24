import { describe, expect, it } from "vitest";
import { addMonths, byDay, comingDays, isWeekend, monthWeeks, shortLabel } from "./calendarGrid";

describe("monthWeeks", () => {
  it("starts on Monday and fills the first and last week", () => {
    const weeks = monthWeeks("2024-02"); // the 1st is a Thursday, a leap year
    expect(weeks).toHaveLength(5);
    expect(weeks[0]).toEqual([
      "2024-01-29", "2024-01-30", "2024-01-31", "2024-02-01", "2024-02-02", "2024-02-03", "2024-02-04",
    ]);
    expect(weeks[4][3]).toBe("2024-02-29");
    expect(weeks[4][6]).toBe("2024-03-03");
  });

  it("has four weeks for a February that starts on a Monday, six when a month needs them", () => {
    expect(monthWeeks("2021-02")).toHaveLength(4);
    expect(monthWeeks("2023-10")).toHaveLength(6); // starts on a Sunday, 31 days
  });

  it("does not skip or repeat a day where the clocks change", () => {
    const days = monthWeeks("2024-03").flat();
    expect(new Set(days).size).toBe(days.length);
    expect(days).toContain("2024-03-31");
  });
});

it("steps over the year's end both ways", () => {
  expect(addMonths("2024-12", 1)).toBe("2025-01");
  expect(addMonths("2024-01", -1)).toBe("2023-12");
});

it("knows a weekend", () => {
  expect([isWeekend("2024-02-02"), isWeekend("2024-02-03"), isWeekend("2024-02-04")]).toEqual([false, true, true]);
});

it("lists whole days until the list is full, the first one always", () => {
  const e = (date: string, n: number) => Array.from({ length: n }, () => ({ date }));
  const days = byDay([...e("2024-02-01", 1), ...e("2024-02-05", 9), ...e("2024-02-06", 1), ...e("2024-02-09", 4)]);
  expect(comingDays(days, "2024-02-02", 8)).toEqual(["2024-02-05"]);
  expect(comingDays(days, "2024-02-06", 8)).toEqual(["2024-02-06", "2024-02-09"]);
  expect(comingDays(days, "2024-02-10", 8)).toEqual([]);
});

it("shortens an event to what fits in a day", () => {
  const label = (kind: string, ticker: string | null, text: string, action?: string) =>
    shortLabel({ kind, ticker, label: text, action });
  expect(label("macro", null, "CPI — December release")).toBe("CPI");
  expect(label("earnings", "AAA", "AAA reports")).toBe("AAA");
  expect(label("dividend", "AAA", "AAA ex-dividend")).toBe("AAA ex-div");
  expect(label("dividend", "AAA", "AAA dividend payment")).toBe("AAA pays");
  expect(label("advisor", "AAA", "AAA trim to 10% — last day to act", "trim")).toBe("AAA trim");
});
