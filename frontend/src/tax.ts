// The Tax page's pure helpers (stage 12, E2): labels, the notes a sale row
// carries, the totals lines and the CSV link. No React, no fetch.

import { taxQuery } from "./api/client";
import type { TaxMethod, TaxReport, TaxSale, TaxSalePart } from "./api/client";
import { fmtMoney, fmtNum } from "./format";

export const METHOD_LABEL: Record<TaxMethod, string> = {
  average: "Average cost",
  fifo: "First in, first out",
};

/** What the method means, in one line, for the picker's hint. */
export const METHOD_HINT: Record<TaxMethod, string> = {
  average:
    "A sale's cost is the average cost of all the shares you held then, as the Holdings page counts it.",
  fifo:
    "A sale uses up your oldest purchases first; each purchase it takes is its own line (a lot).",
};

/** "395 days", "1 day", "—". */
export function daysText(days: number | null | undefined): string {
  if (days == null) return "—";
  return `${fmtNum(days, 0)} day${days === 1 ? "" : "s"}`;
}

/** Shares, up to six decimals: "12", "0.123456". */
export function sharesText(quantity: number): string {
  return fmtNum(quantity, 6);
}

/** The notes under a sale: why it is (or part of it is) left out of the
 * totals, and what the app read on its way. Plain words, one per flag. */
export function saleNotes(sale: TaxSale, taxCurrency: string): string[] {
  const notes: string[] = [];
  for (const flag of sale.flags) {
    if (flag === "no_rate") {
      notes.push(`No stored ${sale.currency} → ${taxCurrency} rate near ${sale.date}: left out of the totals.`);
    } else if (flag === "no_buy_rate") {
      notes.push(`A purchase in its cost has no stored rate: the cost in ${taxCurrency} is unknown, so it is left out of the totals.`);
    } else if (flag === "currency_unknown") {
      notes.push("The app does not know yet whether this London ticker trades in pounds or dollars: left out of the totals.");
    } else if (flag === "oversold") {
      notes.push(
        `Sold ${sharesText(sale.unmatched_quantity)} more than the book held: no purchase to set against them, so their cost is unknown and they are not in the totals.`,
      );
    } else if (flag === "split") {
      notes.push("A split typed as extra shares is counted as the split (same cost, same purchase dates).");
    }
  }
  return notes;
}

/** A dividend, interest or fee row's note, when it is left out. */
export function rowNote(flags: string[], currency: string, taxCurrency: string): string {
  if (flags.includes("currency_unknown")) return "currency not known yet: left out";
  if (flags.includes("no_rate")) return `no stored ${currency} → ${taxCurrency} rate: left out`;
  return "";
}

/** The first cell of a part's sub-row. */
export function partLabel(part: TaxSalePart): string {
  if (part.kind === "unmatched") return "Not in the book: cost unknown";
  if (part.kind === "pool") return `Average cost, from ${part.acquired ?? "—"}`;
  const rsu = part.source === "RSU" ? " (RSU, at its vest price)" : "";
  return `Lot bought ${part.acquired ?? "—"}${rsu}`;
}

/** What the "held" figure of a sale counts from, for its tooltip. */
export function heldTitle(sale: TaxSale, method: TaxMethod): string {
  if (method === "average") {
    return (
      "Average cost has no lots: counted from the shares' average purchase date" +
      (sale.acquired ? ` (${sale.acquired}, weighted by quantity)` : "") +
      (sale.held_since ? `; first bought ${sale.held_since}` : "")
    );
  }
  return "Days from the lot's purchase to the sale";
}

/** Whether the picked method or currency differ from the saved ones. */
export function picksDiffer(report: TaxReport): boolean {
  return report.method !== report.defaults.method || report.currency !== report.defaults.currency;
}

/** The CSV of exactly what is on screen. */
export function csvHref(report: TaxReport): string {
  return `/api/portfolio/tax${taxQuery(
    { year: report.year, method: report.method, currency: report.currency },
    "csv",
  )}`;
}

export interface TotalLine {
  label: string;
  value: string;
  note?: string;
  /** A total that is not part of the sum above it (the fees). */
  info?: boolean;
}

/** The totals panel, line by line, each saying what is in it. */
export function totalsLines(report: TaxReport): TotalLine[] {
  const t = report.totals;
  const ccy = report.currency;
  const s = t.sales;
  const lines: TotalLine[] = [
    {
      label: `Sales proceeds (${s.counted} sale${s.counted === 1 ? "" : "s"})`,
      value: fmtMoney(s.proceeds, ccy),
      note: "what you received, after the sell fees",
    },
    {
      label: "Cost of the shares sold",
      value: fmtMoney(s.cost, ccy),
      note: "what you paid for them, buy fees included",
    },
    {
      label: "Net gain on sales",
      value: fmtMoney(s.gain, ccy),
      note: `proceeds minus cost: gains ${fmtMoney(s.gains, ccy)}, losses ${fmtMoney(s.losses, ccy)}`,
    },
  ];
  if (s.left_out > 0) {
    lines.push({
      label: "Sales left out",
      value: String(s.left_out),
      note: "no stored exchange rate for a date they need: see the notes in the table",
    });
  }
  if (s.unmatched_count > 0) {
    lines.push({
      label: "Shares sold beyond the book",
      value: fmtMoney(s.unmatched_proceeds, ccy),
      note:
        "proceeds of shares with no purchase in the book (a statement that starts mid-way?): cost unknown, not in the sales figures above",
    });
  }
  lines.push(
    {
      label: `Dividends (${t.dividends.count})`,
      value: fmtMoney(t.dividends.amount, ccy),
      note: "as recorded; the tax withheld is not known to the app" +
        (t.dividends.left_out ? `; ${t.dividends.left_out} left out (no rate)` : ""),
    },
    {
      label: `Interest (${t.interest.count})`,
      value: fmtMoney(t.interest.amount, ccy),
      note: t.interest.left_out ? `${t.interest.left_out} left out (no rate)` : undefined,
    },
    {
      label: `Rewards (${t.rewards.count})`,
      value: fmtMoney(t.rewards.amount, ccy),
      note: t.rewards.left_out ? `${t.rewards.left_out} left out (no rate)` : undefined,
    },
    {
      label: `Trade fees (${t.fees.count})`,
      value: fmtMoney(t.fees.amount, ccy),
      note: "for information: already inside the cost and proceeds above, do not deduct them again",
      info: true,
    },
  );
  return lines;
}
