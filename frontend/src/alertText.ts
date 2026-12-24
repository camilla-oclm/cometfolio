import { AlertRule } from "./api/client";
import { fmtMoney } from "./format";

/** Human-readable alert condition ("price ≥ $150") — shared by the Alerts
 * page and the app shell's browser notifications. It lives outside the page
 * so notifying doesn't drag the whole (lazy-loaded) page into the shell
 * chunk. */
export function alertConditionText(
  rule: AlertRule,
  threshold: number,
  currency: string
): string {
  switch (rule) {
    case "PRICE_ABOVE":
      return `price ≥ ${fmtMoney(threshold, currency)}`;
    case "PRICE_BELOW":
      return `price ≤ ${fmtMoney(threshold, currency)}`;
    case "DAY_GAIN":
      return `day gain ≥ ${threshold}%`;
    case "DAY_LOSS":
      return `day loss ≥ ${threshold}%`;
    case "COST_ABOVE":
      return `${threshold}% above my cost`;
    case "COST_BELOW":
      return `${threshold}% below my cost`;
  }
}

/** Tone for a fired alert: upside rules are good news, downside rules bad. */
export function triggerTone(rule: AlertRule): "bullish" | "bearish" {
  return rule === "PRICE_ABOVE" || rule === "DAY_GAIN" || rule === "COST_ABOVE"
    ? "bullish"
    : "bearish";
}

/** The options an alert has on, as short words for its row's chips. */
export function alertOptionWords(a: { repeat: boolean; session_only: boolean }): string[] {
  const words: string[] = [];
  if (a.repeat) words.push("repeats");
  if (a.session_only) words.push("regular session");
  return words;
}

/** What a cost alert triggers at, in words: "avg cost $100.00 → $120.00",
 * or that the ticker is not held now (it cannot fire until it is again). */
export function costTriggerText(
  a: { held: boolean | null; avg_cost: number | null; trigger_price: number | null },
  currency: string
): string | null {
  if (a.held === null) return null;
  if (!a.held || a.avg_cost == null || a.trigger_price == null) {
    return "not held now, so it can't fire";
  }
  return `avg cost ${fmtMoney(a.avg_cost, currency)} → ${fmtMoney(a.trigger_price, currency)}`;
}
