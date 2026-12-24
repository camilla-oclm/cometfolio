import type { PastClose, TxType } from "./api/client";
import { fmtDay, fmtNum } from "./format";

/** Small rules the transaction form and the Calendar page share, kept out of
 * the components so they can be tested without a DOM. */

/** The API's answer to a SELL larger than the position held on its date
 * starts with this (backend `_refuse_oversell`); the form offers "record it
 * anyway" only for that answer, never for any other 422. */
export function isOversellError(message: string): boolean {
  return message.startsWith("You hold ");
}

const TRADE_WORDS: Record<TxType, string> = {
  BUY: "purchase",
  SELL: "sale",
  DIVIDEND: "dividend",
  RSU: "stock grant",
};

/** A trade in one line, for "Added: …": "purchase of 5 AAPL at 250 on 1 Aug". */
export function tradeLine(t: { type: TxType; ticker: string; quantity: number; price: number; date: string }): string {
  return t.type === "DIVIDEND"
    ? `dividend of ${fmtNum(t.price)} from ${t.ticker} on ${fmtDay(t.date)}`
    : `${TRADE_WORDS[t.type]} of ${fmtNum(t.quantity, 4)} ${t.ticker} at ${fmtNum(t.price)} on ${fmtDay(t.date)}`;
}

/** A trade dated more than `years` calendar years before `today` is almost
 * always a typo (2005 for 2025): ask before saving. Both are YYYY-MM-DD. */
export function isVeryOldDate(date: string, today: string, years = 20): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !/^\d{4}-\d{2}-\d{2}$/.test(today)) return false;
  const cutoff = `${Number(today.slice(0, 4)) - years}${today.slice(4)}`.padStart(10, "0");
  return date < cutoff;
}

/** A date field's value once it is a real day: typing a year passes through
 * 0002, 0020 and 0202, and nothing traded then is worth a lookup. */
export function isWholeDate(date: string): boolean {
  return /^\d{4}-\d{2}-\d{2}$/.test(date) && date >= "1970-01-01";
}

/** The closing price beside the form's price label: "close 1 Dec: 45.2 USD". */
export function pastCloseHint(c: PastClose): string {
  if (c.price == null || c.day == null) return "no closing price found";
  return `close ${fmtDay(c.day)}: ${c.price} ${c.currency}`;
}

/** Which share count that price is on, when the share has split since. */
export function pastCloseSplitNote(c: PastClose): string | null {
  if (c.price == null) return null;
  const list = (labels: string[]) =>
    `the ${labels.join(" and ")} split${labels.length === 1 ? "" : "s"}`;
  if (c.before_splits.length > 0)
    return (
      `Price as it was that day, before ${list(c.before_splits)}: enter the shares you bought ` +
      "then. The app offers the split once the trade is in."
    );
  if (c.after_splits.length > 0)
    return `Price counted after ${list(c.after_splits)}, like your other trades: enter the shares on the new count.`;
  return null;
}

/** Days from `today` (YYYY-MM-DD) to `end` (YYYY-MM-DD), whole days; negative
 * once `end` has passed. */
export function daysUntil(end: string, today: string): number {
  const a = Date.UTC(+end.slice(0, 4), +end.slice(5, 7) - 1, +end.slice(8, 10));
  const b = Date.UTC(+today.slice(0, 4), +today.slice(5, 7) - 1, +today.slice(8, 10));
  return Math.round((a - b) / 86_400_000);
}

/** The macro table's yearly-update notice shows when its last date is fewer
 * than this many days away (or already past). */
export const MACRO_NOTICE_DAYS = 60;

export function macroTableNeedsUpdate(end: string | null | undefined, today: string): boolean {
  return !!end && daysUntil(end, today) < MACRO_NOTICE_DAYS;
}

/** Browser tab title for a page: "Watchlist · Cometfolio". */
export function pageTitle(label: string | undefined): string {
  return label ? `${label} · Cometfolio` : "Cometfolio";
}
