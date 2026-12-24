import type { ContributionReport, ContributionRow } from "./api/client";

export const TOP_N = 5;

export interface Movers {
  gains: ContributionRow[];
  losses: ContributionRow[];
  /** The names not shown, in points (so the shown rows plus this add up to the total). */
  otherPp: number;
  otherCount: number;
}

/** The five biggest gains and the five biggest losses (fewer when fewer
 * moved; a name that moved nothing is in neither), and what the rest added.
 * `rows` come biggest gain first from the server; this does not rely on it. */
export function topMovers(rows: ContributionRow[], n = TOP_N): Movers {
  const gains = rows
    .filter((r) => r.contribution_pp > 0)
    .sort((a, b) => b.contribution_pp - a.contribution_pp)
    .slice(0, n);
  const losses = rows
    .filter((r) => r.contribution_pp < 0)
    .sort((a, b) => a.contribution_pp - b.contribution_pp)
    .slice(0, n);
  const shown = new Set([...gains, ...losses].map((r) => r.ticker));
  const rest = rows.filter((r) => !shown.has(r.ticker) && r.contribution_pp !== 0);
  return {
    gains,
    losses,
    otherPp: Math.round(rest.reduce((s, r) => s + r.contribution_pp, 0) * 100) / 100,
    otherCount: rest.length,
  };
}

/** True when the period had nothing to show: no measurable return, or no name moved. */
export function nothingMoved(report: ContributionReport): boolean {
  return report.twr_pct == null || report.contributions.length === 0;
}

/** "5 Jan to 17 Nov" style range, in the same plain words as the rest of the
 * app; with the years once it spans two ("24 Nov 2025 to 23 Dec 2026"). */
export function windowLabel(anchor: string | null, asOf: string | null): string {
  if (!anchor || !asOf) return "";
  const f = (iso: string) =>
    new Date(`${iso}T00:00:00`).toLocaleDateString("en-GB", {
      day: "numeric",
      month: "short",
      ...(anchor.slice(0, 4) === asOf.slice(0, 4) ? {} : { year: "numeric" }),
    });
  return `${f(anchor)} to ${f(asOf)}`;
}
