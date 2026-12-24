/** The Calendar page's month grid. Days are YYYY-MM-DD strings throughout;
 * the sums are done in UTC, so no time zone or clock change can move a day. */

const DAY_MS = 86_400_000;

function utc(iso: string): number {
  return Date.UTC(+iso.slice(0, 4), +iso.slice(5, 7) - 1, +iso.slice(8, 10));
}

function iso(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

/** The month a day is in, "YYYY-MM". */
export function monthOf(day: string): string {
  return day.slice(0, 7);
}

/** The month `n` months after (or before) "YYYY-MM". */
export function addMonths(month: string, n: number): string {
  return iso(Date.UTC(+month.slice(0, 4), +month.slice(5, 7) - 1 + n, 1)).slice(0, 7);
}

/** The weeks a month's page shows, Monday first, with the days of the months
 * around it that fill the first and the last week. */
export function monthWeeks(month: string): string[][] {
  const first = utc(`${month}-01`);
  const last = utc(`${addMonths(month, 1)}-01`) - DAY_MS;
  const lead = (new Date(first).getUTCDay() + 6) % 7; // days since Monday
  const weeks: string[][] = [];
  for (let d = first - lead * DAY_MS; d <= last; d += 7 * DAY_MS)
    weeks.push(Array.from({ length: 7 }, (_, i) => iso(d + i * DAY_MS)));
  return weeks;
}

export function isWeekend(day: string): boolean {
  const d = new Date(utc(day)).getUTCDay();
  return d === 0 || d === 6;
}

/** A day in words, in the reader's language. */
export function dayWords(day: string, options: Intl.DateTimeFormatOptions): string {
  return new Date(utc(day)).toLocaleDateString(undefined, { ...options, timeZone: "UTC" });
}

/** The events by day, each day in the feed's order. */
export function byDay<T extends { date: string }>(events: T[]): Map<string, T[]> {
  const days = new Map<string, T[]>();
  for (const e of events) {
    const list = days.get(e.date);
    if (list) list.push(e);
    else days.set(e.date, [e]);
  }
  return days;
}

/** The next days with events, whole days, until `limit` events are listed (the
 * first day always is): the list stays about as tall as the grid beside it. */
export function comingDays(days: Map<string, unknown[]>, today: string, limit: number): string[] {
  const out: string[] = [];
  let count = 0;
  for (const d of [...days.keys()].filter((k) => k >= today).sort()) {
    count += days.get(d)!.length;
    if (out.length > 0 && count > limit) break;
    out.push(d);
  }
  return out;
}

/** What a day's cell has room for: the ticker, or a macro event without its
 * period ("CPI — December release" is "CPI"). The full text is in the list. */
export function shortLabel(e: { kind: string; ticker: string | null; label: string; action?: string }): string {
  if (!e.ticker) return e.label.split(" — ")[0];
  if (e.kind === "advisor") return e.action ? `${e.ticker} ${e.action}` : e.ticker;
  if (e.kind === "dividend") return `${e.ticker} ${e.label.includes("payment") ? "pays" : "ex-div"}`;
  return e.ticker;
}
