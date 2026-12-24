import type { ShadowBookResponse } from "./api/client";
import { fmtDay, fmtPct1 } from "./format";

const signed = (v: number) => `${v > 0 ? "+" : ""}${fmtPct1(v)}`;

/** The dashed line in one sentence: what following the adviser would have made
 * of the same money, against what was done. */
export function adviceLine(
  s: Pick<ShadowBookResponse, "since" | "shadow_pct" | "actual_pct" | "benchmark_pct" | "applied" | "calls">,
  market: string,
): string {
  if (s.since == null || s.shadow_pct == null || s.actual_pct == null)
    return "Dashed line: your portfolio had you followed the adviser. Too early to compare.";
  const gap = Math.abs(s.shadow_pct - s.actual_pct).toFixed(1);
  const verdict =
    gap === "0.0" ? "made no difference" : `left you ${gap} points ${s.shadow_pct > s.actual_pct ? "better" : "worse"} off`;
  return (
    `Dashed line: following the adviser since ${fmtDay(s.since)} would have ${verdict} ` +
    `(${signed(s.shadow_pct)} instead of ${signed(s.actual_pct)}` +
    `${s.benchmark_pct != null ? `; ${market} ${signed(s.benchmark_pct)}` : ""}). ` +
    `Counts the ${s.applied.length} of ${s.calls} suggestions that name an amount to trade.`
  );
}
