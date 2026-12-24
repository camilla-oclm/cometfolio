import type { MoodName, NewsArticle } from "./api/client";
import { parseServerDate } from "./format";

/** How many ticker chips the News page shows before "more". */
export const CHIPS_SHOWN = 14;

function localDay(d: Date): string {
  const two = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

/** The day an article stands under: published, else when it was fetched. */
export function articleDay(a: Pick<NewsArticle, "published_at" | "fetched_at">): string {
  return localDay(parseServerDate(a.published_at ?? a.fetched_at));
}

/** "Today", "Yesterday", else "Mon 9 Sep" (with the year outside this one). */
export function dayLabel(day: string, now: Date = new Date()): string {
  if (day === localDay(now)) return "Today";
  const y = new Date(now);
  y.setDate(y.getDate() - 1);
  if (day === localDay(y)) return "Yesterday";
  const d = new Date(`${day}T00:00:00`);
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    ...(d.getFullYear() === now.getFullYear() ? {} : { year: "numeric" }),
  });
}

/** The list as one block per day, newest day first; the order inside a day
 * is the list's own. */
export function groupByDay<T extends Pick<NewsArticle, "published_at" | "fetched_at">>(
  articles: T[],
): { day: string; articles: T[] }[] {
  const days = new Map<string, T[]>();
  for (const a of articles) {
    const day = articleDay(a);
    days.set(day, [...(days.get(day) ?? []), a]);
  }
  return [...days.entries()]
    .sort(([a], [b]) => b.localeCompare(a))
    .map(([day, list]) => ({ day, articles: list }));
}

/** "cnbc.com" for "www.cnbc.com". */
export function sourceName(source: string): string {
  return source.replace(/^www\./i, "") || "unknown source";
}

/** The chips on show: the first ones in the app's order (holdings, then the
 * watchlist), plus the ticker being read wherever it stands. */
export function shownNames(names: MoodName[], current: string, all: boolean): MoodName[] {
  if (all || names.length <= CHIPS_SHOWN) return names;
  const first = names.slice(0, CHIPS_SHOWN);
  const reading = names.slice(CHIPS_SHOWN).find((n) => n.ticker === current);
  return reading ? [...first, reading] : first;
}
