import { HistoryPoint, PerformancePoint, ShadowPoint } from "./api/client";

/** Dashboard chart period pills: {label, trailing days} — null = all. */
export const PERIODS: { label: string; days: number | null }[] = [
  { label: "1mo", days: 30 },
  { label: "3mo", days: 91 },
  { label: "6mo", days: 182 },
  { label: "1y", days: 365 },
  { label: "All", days: null },
];

/** The first day a trailing window keeps: local date minus N days, read as a
 * UTC date (toISOString). Exported so the What moved it panel asks the server
 * for exactly the window the chart draws. */
export function cutoff(days: number | null): string | null {
  if (days == null) return null;
  const d = new Date();
  d.setDate(d.getDate() - days);
  return d.toISOString().slice(0, 10);
}

/** Trailing window of the TWR series, REBASED to 100 at the window start —
 * the full series is indexed to its own beginning, so a slice without
 * rebasing would start mid-san at whatever the index reached by then. Each
 * line rebases on its own first value in the window (benchmark may lead
 * with nulls). */
export function windowPerformance(
  points: PerformancePoint[],
  days: number | null
): PerformancePoint[] {
  const cut = cutoff(days);
  if (!cut) return points;
  const win = points.filter((p) => p.date >= cut);
  const p0 = win.find((p) => p.portfolio != null)?.portfolio;
  const b0 = win.find((p) => p.benchmark != null)?.benchmark;
  return win.map((p) => ({
    date: p.date,
    portfolio: p0 ? (p.portfolio / p0) * 100 : p.portfolio,
    benchmark: p.benchmark != null && b0 ? (p.benchmark / b0) * 100 : null,
  }));
}

/** Trailing window of the value/invested series — absolute money, no rebase. */
export function windowHistory(
  points: HistoryPoint[],
  days: number | null
): HistoryPoint[] {
  const cut = cutoff(days);
  return cut ? points.filter((p) => p.date >= cut) : points;
}

/** The shadow book's line over the same trailing window, rebased to 100 on
 * its own first value in the window like the other two lines — keyed by
 * date so the performance chart can align it to its own axis. */
export function windowShadow(points: ShadowPoint[], days: number | null): Map<string, number> {
  const cut = cutoff(days);
  const win = cut ? points.filter((p) => p.date >= cut) : points;
  const s0 = win.find((p) => p.shadow != null)?.shadow;
  const out = new Map<string, number>();
  for (const p of win) {
    if (p.shadow != null) out.set(p.date, s0 ? (p.shadow / s0) * 100 : p.shadow);
  }
  return out;
}
