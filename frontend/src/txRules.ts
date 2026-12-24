/** Small rules the transaction form and the Calendar page share, kept out of
 * the components so they can be tested without a DOM. */

/** The API's answer to a SELL larger than the position held on its date
 * starts with this (backend `_refuse_oversell`); the form offers "record it
 * anyway" only for that answer, never for any other 422. */
export function isOversellError(message: string): boolean {
  return message.startsWith("You hold ");
}

/** A trade dated more than `years` calendar years before `today` is almost
 * always a typo (2005 for 2025): ask before saving. Both are YYYY-MM-DD. */
export function isVeryOldDate(date: string, today: string, years = 20): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !/^\d{4}-\d{2}-\d{2}$/.test(today)) return false;
  const cutoff = `${Number(today.slice(0, 4)) - years}${today.slice(4)}`.padStart(10, "0");
  return date < cutoff;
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
