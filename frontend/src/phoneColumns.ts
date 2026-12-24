// The phone's own column choice for the Holdings and Watchlist tables
// (2026-11-17): which data columns show beside the ticker. Saved per browser,
// apart from the desktop choice (columnChoice.ts). Pure load / save / toggle
// logic (storage is passed in), like columnChoice.ts.
//
// A phone table has room for the ticker and a few data columns, so the choice
// is capped per table (`max`): Holdings three (its default is three), the
// Watchlist two (its default is two; its price and target cells are wide, and
// some sets of three clip at 390 px). The sweep in the PR checks every allowed
// set at 390 px: nothing clipped.

import { StorageLike } from "./columnChoice";

export interface PhoneOption {
  key: string;
  label: string;
}

export interface PhoneTable {
  /** localStorage key, apart from the desktop one. */
  storageKey: string;
  /** The columns a phone may show, in table order. */
  options: PhoneOption[];
  /** Today's phone columns: what shows until the owner picks. */
  defaults: string[];
  /** The most data columns a phone may show beside the ticker. */
  max: number;
}

export const HOLDINGS_PHONE: PhoneTable = {
  storageKey: "portfolio.holdings.phoneColumns",
  options: [
    { key: "price", label: "Price" },
    { key: "day", label: "Day" },
    { key: "w1", label: "1 week" },
    { key: "m1", label: "1 month" },
    { key: "ytd", label: "Year to date" },
    { key: "value", label: "Value" },
    { key: "pnl", label: "Unrealized P&L" },
    { key: "weight", label: "Weight" },
  ],
  defaults: ["price", "day", "pnl"],
  max: 3,
};

export const WATCHLIST_PHONE: PhoneTable = {
  storageKey: "watchlist.phoneColumns",
  options: [
    { key: "price", label: "Price and day" },
    { key: "trend", label: "Trend" },
    { key: "rsi", label: "RSI(14)" },
    { key: "vs200", label: "vs 200-day" },
    { key: "target", label: "Target and distance" },
    { key: "sent", label: "Sentiment" },
  ],
  defaults: ["price", "target"],
  max: 2,
};

/** A list of keys made valid: only allowed keys, once each, in table order,
 * at most `max` of them (the first ones in table order). */
export function cleanChoice(t: PhoneTable, keys: unknown): string[] {
  if (!Array.isArray(keys)) return [];
  const wanted = new Set(keys.filter((k): k is string => typeof k === "string"));
  return t.options.filter((o) => wanted.has(o.key)).map((o) => o.key).slice(0, t.max);
}

/** The saved choice, or the default when nothing valid is saved (or storage is blocked). */
export function loadPhoneColumns(t: PhoneTable, storage: StorageLike | null): string[] {
  try {
    const raw = storage?.getItem(t.storageKey);
    const saved = raw ? cleanChoice(t, JSON.parse(raw)) : [];
    return saved.length > 0 ? saved : [...t.defaults];
  } catch {
    return [...t.defaults];
  }
}

/** After a click on an option: one off, or one on while there is room.
 * The last one stays (a table needs a column beside the ticker). */
export function togglePhoneColumn(t: PhoneTable, chosen: string[], key: string): string[] {
  if (!t.options.some((o) => o.key === key)) return chosen;
  if (chosen.includes(key)) return chosen.length > 1 ? chosen.filter((k) => k !== key) : chosen;
  if (chosen.length >= t.max) return chosen;
  return cleanChoice(t, [...chosen, key]);
}

/** False when the choice could not be kept (storage blocked or full). */
export function savePhoneColumns(t: PhoneTable, storage: StorageLike | null, chosen: string[]): boolean {
  try {
    if (!storage) return false;
    storage.setItem(t.storageKey, JSON.stringify(chosen));
    return true;
  } catch {
    return false;
  }
}

export function resetPhoneColumns(t: PhoneTable, storage: StorageLike | null): void {
  try {
    storage?.removeItem(t.storageKey);
  } catch {
    /* blocked storage: nothing to forget */
  }
}

/** The classes of one table cell: the desktop choice hides it above 800 px
 * (hide-lg), the phone choice below (hide-sm). */
export function columnClass(desktopOn: boolean, phoneOn: boolean, extra = ""): string | undefined {
  const c = [extra, desktopOn ? "" : "hide-lg", phoneOn ? "" : "hide-sm"].filter(Boolean).join(" ");
  return c || undefined;
}
