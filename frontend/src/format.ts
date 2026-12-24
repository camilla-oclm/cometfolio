// Money formatting is currency-aware. The base currency is loaded from
// settings at startup (see App.tsx); per-holding native amounts pass an
// explicit currency.

import { CATEGORICAL } from "./chartTheme";

let baseCurrency = "USD";
const formatters = new Map<string, Intl.NumberFormat>();
const compactFormatters = new Map<string, Intl.NumberFormat>();

export function setBaseCurrency(ccy: string) {
  baseCurrency = ccy;
}

export function getBaseCurrency(): string {
  return baseCurrency;
}

export function currencySymbol(ccy?: string): string {
  const c = ccy ?? baseCurrency;
  const symbols: Record<string, string> = {
    USD: "$", EUR: "€", GBP: "£", JPY: "¥", CHF: "CHF ", CAD: "C$", AUD: "A$",
  };
  return symbols[c] ?? `${c} `;
}

function formatter(ccy: string, compact: boolean): Intl.NumberFormat {
  const cache = compact ? compactFormatters : formatters;
  let f = cache.get(ccy);
  if (!f) {
    try {
      f = new Intl.NumberFormat("en-US", {
        style: "currency",
        currency: ccy,
        maximumFractionDigits: 2,
        ...(compact ? { notation: "compact", maximumFractionDigits: 1 } : {}),
      });
    } catch {
      f = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
    }
    cache.set(ccy, f);
  }
  return f;
}

export function fmtMoney(v: number | null | undefined, ccy?: string): string {
  return v == null ? "—" : formatter(ccy ?? baseCurrency, false).format(v);
}

export function fmtCompact(v: number | null | undefined, ccy?: string): string {
  return v == null ? "—" : formatter(ccy ?? baseCurrency, true).format(v);
}

export function fmtPct(v: number | null | undefined, signed = true): string {
  if (v == null) return "—";
  const s = signed && v > 0 ? "+" : "";
  return `${s}${v.toFixed(2)}%`;
}

/** One-decimal unsigned percent (weights, distances-to-level): "11.1%". */
export function fmtPct1(v: number | null | undefined): string {
  return v == null ? "—" : `${v.toFixed(1)}%`;
}

export function fmtNum(v: number | null | undefined, digits = 2): string {
  return v == null ? "—" : v.toLocaleString("en-US", { maximumFractionDigits: digits });
}

/** A split ratio (shares after ÷ shares before, as the API takes it) in
 * broker words: 2 → "2-for-1 split", 0.5 → "1-for-2 reverse split". */
export function fmtSplit(ratio: number): string {
  return ratio >= 1
    ? `${fmtNum(ratio, 4)}-for-1 split`
    : `1-for-${fmtNum(1 / ratio, 4)} reverse split`;
}

export function toneColor(v: number | null | undefined): string {
  if (v == null || v === 0) return "var(--muted)";
  return v > 0 ? "var(--green)" : "var(--red)";
}

/** Parse an API timestamp into a Date.
 *
 * SQLite-backed model datetimes are stored as UTC but serialize WITHOUT a
 * timezone (e.g. "2026-07-21T09:06:21.082659"); JS `new Date()` would read
 * those as *local* time, shifting every displayed time by the viewer's offset.
 * Append "Z" when a datetime carries no timezone so it parses as UTC. Strings
 * that already have an offset (…Z or ±hh:mm, e.g. /api/status times) and bare
 * dates (no time-of-day to shift) are left untouched. */
/** Today's calendar day where the user is, as YYYY-MM-DD. `toISOString()`
 * gives the UTC day, which is still yesterday for the first hours of a
 * European morning — wrong as a date-input default and as a "stale" test. */
export function todayLocalISO(now: Date = new Date()): string {
  const shifted = new Date(now.getTime() - now.getTimezoneOffset() * 60_000);
  return shifted.toISOString().slice(0, 10);
}

/** Whether the user's local calendar day is a Saturday or Sunday — the
 * weekend framing ("Last session", "markets are closed") keys on the
 * viewer's day like todayLocalISO does, not on an exchange calendar the
 * frontend doesn't have. */
export function isWeekendLocal(now: Date = new Date()): boolean {
  const day = now.getDay();
  return day === 0 || day === 6;
}

/** The session a report's closes belong to (2026-09-06 review U17): the
 * price store never holds today's bar, so a report written on any day
 * reads the closes of the last trading day BEFORE its local day — Friday's
 * for a Saturday, Sunday or Monday report, Monday's for a Tuesday one.
 * "after Fri 4 Sep close". */
export function sessionLabel(iso: string): string {
  const d = parseServerDate(iso);
  const day = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  do {
    day.setDate(day.getDate() - 1);
  } while (day.getDay() === 0 || day.getDay() === 6);
  const text = day.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  return `after ${text} close`;
}

export function parseServerDate(iso: string): Date {
  const hasTz = /[Zz]$|[+-]\d{2}:?\d{2}$/.test(iso);
  return new Date(iso.includes("T") && !hasTz ? iso + "Z" : iso);
}

/** Compact relative age of a timestamp: "now", "5h", "3d", "2mo". */
export function fmtAge(iso: string): string {
  const ms = Date.now() - parseServerDate(iso).getTime();
  const hours = Math.floor(ms / 3_600_000);
  if (hours < 1) return "now";
  if (hours < 24) return `${hours}h`;
  const days = Math.floor(hours / 24);
  if (days < 60) return `${days}d`;
  return `${Math.floor(days / 30)}mo`;
}

/** "Tue 9 Sep, 06:28" — a datetime stamp for humans (2026-09-09 review F4:
 * the locale's long form, "9/9/2026, 6:28:10 AM", was the widest string in
 * the app and truncated inside the report picker). Same locale options as
 * the day forms everywhere else. */
export function fmtStamp(iso: string): string {
  const d = parseServerDate(iso);
  const day = d.toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
  const time = d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  return `${day}, ${time}`;
}

/** "9 Sep" for a server datetime stamp ("9 Sep 2025" outside this year). */
export function fmtDayStamp(iso: string): string {
  const d = parseServerDate(iso);
  const thisYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    ...(thisYear ? {} : { year: "numeric" }),
  });
}

/** "9 Sep" for a calendar day, YYYY-MM-DD ("9 Sep 2025" outside this year).
 * Read as a local day: `new Date("2026-09-09")` is midnight UTC, the evening
 * before for anyone west of it. */
export function fmtDay(iso: string): string {
  const d = new Date(`${iso}T00:00:00`);
  const thisYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    ...(thisYear ? {} : { year: "numeric" }),
  });
}

/** "06:28" — a time of day. */
export function fmtTime(d: Date): string {
  return d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
}

/** "Apr 2049" for a "YYYY-MM" month label — the Goal page's ETA and
 * projection months (2026-09-14: they printed as "2049-04"). */
export function fmtMonth(ym: string): string {
  return new Date(ym + "-01T00:00:00").toLocaleDateString(undefined, { month: "short", year: "numeric" });
}

/** Theme chip colours (2026-11-01): the charts' validated categorical
 * order, so a theme reads like a chart series. A theme stores its slot (the
 * backend picks the least used one, PALETTE_SIZE = 8) and keeps its colour
 * when another theme goes; every chip carries the theme's name, so colour
 * is never the only cue. */
export const THEME_COLORS = CATEGORICAL;

export function themeColor(slot: number | null | undefined): string {
  const n = THEME_COLORS.length;
  return THEME_COLORS[(((slot ?? 0) % n) + n) % n];
}

/** "as of 14:05" — when the data on screen was fetched; "" before the first load. */
export function fmtAsOf(at: number | null | undefined): string {
  return at == null ? "" : `as of ${fmtTime(new Date(at))}`;
}
