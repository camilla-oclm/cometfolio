// Stage 11: the pure parts of the Goal page's outside assets (E4) and inflation
// (E5): labels, the signed display of a debt and the real / nominal view.
import type { GoalReport, OtherAssetKind, OtherAssetRow } from "./api/client";

export const KIND_LABELS: Record<OtherAssetKind, string> = {
  savings: "Savings",
  pension: "Pension",
  property: "Property",
  other: "Other",
  debt: "Debt",
};

export const KIND_ORDER: OtherAssetKind[] = ["savings", "pension", "property", "other", "debt"];

export function kindName(kind: string): string {
  return KIND_LABELS[kind as OtherAssetKind] ?? kind;
}

/** The sign a line carries in the wealth total: a debt is subtracted. */
export function signOf(kind: string): 1 | -1 {
  return kind === "debt" ? -1 : 1;
}

/** An asset's latest value as the page writes it: "−$3,000.00" for a debt, so
 * the line reads the way it counts. */
export function signedAmount(row: Pick<OtherAssetRow, "kind">, value: number, fmt: (v: number) => string): string {
  return signOf(row.kind) < 0 ? `−${fmt(Math.abs(value))}` : fmt(value);
}

/** The total wealth in its parts: holdings, cash (null when not derivable)
 * and the outside assets and debts (signed). */
export function wealthParts(g: Pick<GoalReport, "current_value" | "cash_total" | "outside">) {
  return {
    holdings: g.current_value,
    cash: g.cash_total,
    outside: g.outside.total,
    hasOutside: g.outside.count > 0,
  };
}

/** One projected figure in the chosen view: real = nominal x the month's
 * deflator (today's money), nominal as it is. Without inflation, as it is. */
export function inView(value: number | null, deflator: number | undefined, real: boolean): number | null {
  if (value == null) return null;
  return real && deflator != null ? Math.round(value * deflator * 100) / 100 : value;
}

/** The sentence under the projection when inflation is set. */
export function inflationSentence(
  infl: NonNullable<GoalReport["inflation"]>,
  fmt: (v: number) => string,
  reached = false,
): string {
  const rate = `${infl.rate_pct}% a year`;
  if (reached) return `Inflation ${rate}: the target of ${fmt(infl.target_today)} is in today's money.`;
  if (infl.eta_months == null || infl.target_at_eta == null) {
    return (
      `Inflation ${rate}: the target of ${fmt(infl.target_today)} is in today's money, so it rises every month. ` +
      `At this pace the projection does not catch it within ${Math.round(infl.horizon_months / 12)} years.`
    );
  }
  return (
    `Inflation ${rate}: the target of ${fmt(infl.target_today)} is in today's money. ` +
    `By the ETA, in ${infl.years_to_eta} years, you will need ${fmt(infl.target_at_eta)}.`
  );
}
