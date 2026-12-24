// Stage 9 (E1, E9): the words and the chart data for the dividends to
// confirm, the Income panel and the split offers. Pure, so it is tested
// without a page.

import type {
  DividendSuggestion,
  DividendWaiting,
  IncomePeriod,
  IncomeReport,
  SplitOffer,
} from "./api/client";
import { CATEGORICAL, FAINT_LINE } from "./chartTheme";

/** "2-for-1 on 2026-09-15": a split offer the way the holding row says it. */
export function splitOfferLine(o: Pick<SplitOffer, "label" | "date">): string {
  return `${o.label} on ${o.date}`;
}

const CHECK_REASONS: Record<string, string> = {
  no_prices:
    "There are no stored prices for the days of your earlier trades, so the app can't tell whether they already include it.",
  no_priced_trades:
    "Your earlier trades have no price (stock grants at 0), so the app can't tell whether they already include it.",
  small_ratio:
    "The ratio is close to 1 (often a spin-off or a small share change), so prices can't show whether your trades include it.",
  unclear:
    "Your earlier trade prices fit neither the old nor the new share count, so the app can't tell.",
};

/** The sentence under an offer: why it is shown and what Apply would do. */
/** Whether a split ratio is one a company announces (2-for-1, 3-for-2,
 * 1-for-10): it, or its inverse for a reverse split, is a fraction with a
 * denominator of 10 or less. 1.37 is not: Yahoo lists spin-offs and stock
 * dividends that way, and those leave the share count as it was. */
export function isPlainSplitRatio(ratio: number): boolean {
  if (!(ratio > 0)) return false;
  const plain = (r: number) =>
    Array.from({ length: 10 }, (_, i) => r * (i + 1)).some((x) => Math.abs(x - Math.round(x)) < 1e-6 * Math.max(1, x));
  return plain(ratio) || plain(1 / ratio);
}

const UNUSUAL_RATIO =
  " The ratio is unusual for a split: Yahoo lists spin-offs and stock dividends this way. Apply only if your broker shows the share count multiplied by it.";

export function splitOfferDetail(o: SplitOffer): string {
  const one = o.trades === 1;
  const trades = `${o.trades} trade${one ? "" : "s"}`;
  if (o.state === "offer") {
    return (
      `Yahoo lists this split and your ${trades} before it ${one ? "is" : "are"} still on the old share count. Apply rescales ${one ? "it" : "them"} (and the orders, alerts and targets) and reloads the price history.` +
      (isPlainSplitRatio(o.ratio) ? "" : UNUSUAL_RATIO)
    );
  }
  if (o.state === "mixed") {
    return `Some of your ${trades} before it look already adjusted and some don't. Fix those trades by hand, then dismiss this.`;
  }
  return `${CHECK_REASONS[o.reason] ?? "The app can't tell whether your trades include it."} Apply only if your broker still shows the old share count for them.`;
}

/** Whether the offer gets an Apply button ("mixed" does not: applying it
 * would rescale the trades that are already right). */
export function canApply(o: SplitOffer): boolean {
  return o.state === "offer" || o.state === "check";
}

/** Why a ticker's suggestions are not shown. */
export function waitingLine(w: DividendWaiting): string {
  if (w.reason === "split") {
    return `${w.ticker}: waiting for a split (${w.detail}). Apply it or dismiss it on the holding row first; until then the share counts could be off.`;
  }
  if (w.reason === "unit") {
    return `${w.ticker}: the app doesn't know yet whether this listing is priced in pence or pounds. It learns it at the next price refresh.`;
  }
  if (w.reason === "currency") {
    return `${w.ticker}: Yahoo lists these dividends in another currency than the share trades in. Record them by hand.`;
  }
  return `${w.ticker}: not suggested (${w.reason}).`;
}

/** "10 × 0.55" — how a suggestion was worked out (shares, per share). */
export function suggestionMath(s: DividendSuggestion): string {
  const shares = s.shares.toLocaleString("en-US", { maximumFractionDigits: 4 });
  const per = s.per_share.toLocaleString("en-US", { maximumFractionDigits: 6 });
  return `${shares} × ${per}`;
}

export const suggestionKey = (s: { ticker: string; ex_date: string }) => `${s.ticker}|${s.ex_date}`;

/** How many rows a folded list shows before "Show more". */
export const FOLD_AFTER = 5;

export function foldRows<T>(rows: T[], open: boolean, after = FOLD_AFTER): { shown: T[]; hidden: number } {
  if (open || rows.length <= after + 1) return { shown: rows, hidden: 0 };
  return { shown: rows.slice(0, after), hidden: rows.length - after };
}

// ---------- the Income chart ----------

/** Tickers named in the chart; the rest fold into "Other". The validated
 * categorical order has eight hues: seven tickers and a grey Other keep
 * every named one distinct. */
export const MAX_NAMED = 7;
export const OTHER = "Other";
export const OTHER_COLOR = FAINT_LINE;

export interface IncomeSeries {
  name: string;
  color: string;
  data: number[];
}

export interface IncomeChartData {
  categories: string[];
  series: IncomeSeries[];
  /** Total per category, for the tooltip. */
  totals: number[];
}

/** "Nov 26" for "2026-11"; the year as it is for "2026". */
export function periodLabel(key: string): string {
  if (!/^\d{4}-\d{2}$/.test(key)) return key;
  const d = new Date(key + "-01T00:00:00");
  return d.toLocaleDateString("en-GB", { month: "short", year: "2-digit" });
}

/** Stacked bars by ticker. Colours follow the ticker's place in
 * report.tickers (biggest payer over the 24 months first), never the
 * ticker's rank inside one view: switching between months and years keeps
 * every ticker's colour. */
export function incomeChartData(report: IncomeReport, mode: "months" | "years"): IncomeChartData {
  const periods: IncomePeriod[] = mode === "months" ? report.months : report.years;
  const named = report.tickers.slice(0, MAX_NAMED);
  const namedSet = new Set(named);
  const round = (v: number) => Math.round(v * 100) / 100;
  const series: IncomeSeries[] = named.map((t, i) => ({
    name: t,
    color: CATEGORICAL[i % CATEGORICAL.length],
    data: periods.map((p) => round(p.by_ticker[t] ?? 0)),
  }));
  const other = periods.map((p) =>
    round(
      Object.entries(p.by_ticker)
        .filter(([t]) => !namedSet.has(t))
        .reduce((sum, [, v]) => sum + v, 0)
    )
  );
  if (other.some((v) => v > 0)) series.push({ name: OTHER, color: OTHER_COLOR, data: other });
  // A ticker that paid nothing in this view gets no legend entry.
  const kept = series.filter((s) => s.data.some((v) => v > 0));
  return {
    categories: periods.map((p) => periodLabel(p.key)),
    series: kept,
    totals: periods.map((p) => round(p.total)),
  };
}

/** The change from the 12 months before to the last 12, in percent; null
 * when there was nothing before. */
export function yearOnYear(report: Pick<IncomeReport, "last_12m" | "prior_12m">): number | null {
  if (!(report.prior_12m > 0)) return null;
  return (report.last_12m / report.prior_12m - 1) * 100;
}

const NOTE_TEXT: Record<string, string> = {
  split: "waits for a split on the holding row",
  unit: "pence or pounds not known yet",
  currency: "paid in another currency",
  no_history: "Yahoo lists no dividends for it",
};

export function incomeNote(note: string): string {
  return NOTE_TEXT[note] ?? note;
}
