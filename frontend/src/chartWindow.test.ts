import { afterEach, describe, expect, it, vi } from "vitest";
import { windowHistory, windowPerformance, windowShadow } from "./chartWindow";

function iso(daysAgo: number): string {
  const d = new Date();
  d.setDate(d.getDate() - daysAgo);
  return d.toISOString().slice(0, 10);
}

describe("windowPerformance", () => {
  const points = [
    { date: iso(100), portfolio: 100, benchmark: 100 },
    { date: iso(20), portfolio: 180, benchmark: 110 },
    { date: iso(10), portfolio: 200, benchmark: 121 },
    { date: iso(0), portfolio: 190, benchmark: 115.5 },
  ];

  it("passes the full series through untouched for All", () => {
    expect(windowPerformance(points, null)).toEqual(points);
  });

  it("slices and rebases both lines to 100 at the window start", () => {
    const win = windowPerformance(points, 30);
    expect(win.map((p) => p.date)).toEqual([iso(20), iso(10), iso(0)]);
    expect(win[0].portfolio).toBeCloseTo(100);
    expect(win[0].benchmark).toBeCloseTo(100);
    // 180 -> 200 is +11.1% from the window start, not the all-time +100%.
    expect(win[1].portfolio).toBeCloseTo((200 / 180) * 100);
    expect(win[2].benchmark).toBeCloseTo((115.5 / 110) * 100);
  });

  it("rebases the benchmark on its own first non-null value", () => {
    const gappy = [
      { date: iso(20), portfolio: 150, benchmark: null },
      { date: iso(10), portfolio: 165, benchmark: 110 },
      { date: iso(0), portfolio: 180, benchmark: 121 },
    ];
    const win = windowPerformance(gappy, 30);
    expect(win[0].benchmark).toBeNull();
    expect(win[1].benchmark).toBeCloseTo(100);
    expect(win[2].benchmark).toBeCloseTo(110);
  });
});

describe("windowHistory", () => {
  it("slices without rebasing — absolute money stays absolute", () => {
    const points = [
      { date: iso(60), value: 1000, cost_basis: 900, benchmark: null, net_deposited: null },
      { date: iso(5), value: 3000, cost_basis: 2400, benchmark: null, net_deposited: null },
    ];
    expect(windowHistory(points, 30)).toEqual([points[1]]);
    expect(windowHistory(points, null)).toEqual(points);
  });
});

describe("windowShadow", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("rebases the shadow line on its first value in the window, keyed by date", () => {
    const points = [
      { date: "2026-01-01", portfolio: 100, shadow: 100, benchmark: 100 },
      { date: "2026-06-01", portfolio: 110, shadow: 120, benchmark: 105 },
      { date: "2026-06-02", portfolio: 111, shadow: 126, benchmark: 105 },
    ];
    const all = windowShadow(points, null);
    expect(all.get("2026-06-02")).toBeCloseTo(126);
    vi.useFakeTimers({ now: new Date("2026-08-01T12:00:00Z") }); // the window counts back from today
    const win = windowShadow(points, 200); // a window that starts after January
    expect(win.get("2026-06-01")).toBeCloseTo(100);
    expect(win.get("2026-06-02")).toBeCloseTo(105);
    expect(win.has("2026-01-01")).toBe(false);
  });
});
