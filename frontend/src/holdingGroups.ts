// F4: Holdings grouped by theme, sector or currency, with a subtotal per group.
// Pure, so the grouping is tested without a browser.

import { StorageLike } from "./columnChoice";

export type GroupMode = "none" | "theme" | "sector" | "currency";

export const GROUP_MODES: { value: GroupMode; label: string }[] = [
  { value: "none", label: "No grouping" },
  { value: "theme", label: "Theme" },
  { value: "sector", label: "Sector" },
  { value: "currency", label: "Currency" },
];

export interface GroupableHolding {
  ticker: string;
  sector: string;
  currency: string;
  market_value: number | null;
  cost_basis_base: number | null;
  unrealized_pnl: number | null;
  weight_pct: number | null;
}

export interface Subtotal {
  /** Value in the base currency (priced holdings only). */
  value: number;
  weight: number;
  pnl: number;
  /** P&L over the cost of the priced holdings; null with no cost. */
  pnlPct: number | null;
}

export interface HoldingGroup<T> {
  key: string;
  label: string;
  rows: T[];
  subtotal: Subtotal;
}

export const NO_THEME = "No theme";
export const NO_SECTOR = "No sector";
export const NO_CURRENCY = "No currency";

export function subtotalOf(rows: GroupableHolding[]): Subtotal {
  let value = 0;
  let weight = 0;
  let pnl = 0;
  let cost = 0;
  for (const h of rows) {
    weight += h.weight_pct ?? 0;
    if (h.market_value != null) value += h.market_value;
    if (h.market_value != null && h.cost_basis_base != null && h.unrealized_pnl != null) {
      pnl += h.unrealized_pnl;
      cost += h.cost_basis_base;
    }
  }
  return { value, weight, pnl, pnlPct: cost > 1e-9 ? (pnl / cost) * 100 : null };
}

/** Rows split into groups. Rows keep the order they come in (the table's
 * sort applies inside each group); groups run by value, largest first, with
 * the "No theme" / "No sector" group always last. `themeOf` maps a ticker to
 * its theme's name. */
export function groupHoldings<T extends GroupableHolding>(
  rows: T[],
  mode: Exclude<GroupMode, "none">,
  themeOf: (ticker: string) => string | null | undefined,
): HoldingGroup<T>[] {
  const missing = mode === "theme" ? NO_THEME : mode === "sector" ? NO_SECTOR : NO_CURRENCY;
  const keyOf = (h: T): string => {
    const raw =
      mode === "theme" ? themeOf(h.ticker) : mode === "sector" ? h.sector : h.currency;
    return (raw ?? "").trim() || missing;
  };
  const byKey = new Map<string, T[]>();
  for (const h of rows) {
    const k = keyOf(h);
    const list = byKey.get(k);
    if (list) list.push(h);
    else byKey.set(k, [h]);
  }
  const groups = [...byKey.entries()].map(([label, list]) => ({
    key: label,
    label,
    rows: list,
    subtotal: subtotalOf(list),
  }));
  groups.sort((a, b) => {
    if ((a.label === missing) !== (b.label === missing)) return a.label === missing ? 1 : -1;
    return b.subtotal.value - a.subtotal.value || a.label.localeCompare(b.label);
  });
  return groups;
}

const GROUP_KEY = "portfolio.holdings.groupBy";

export function parseGroupMode(raw: unknown): GroupMode {
  return GROUP_MODES.some((m) => m.value === raw) ? (raw as GroupMode) : "none";
}

export function loadGroupMode(storage: StorageLike | null): GroupMode {
  try {
    return parseGroupMode(storage?.getItem(GROUP_KEY));
  } catch {
    return "none";
  }
}

export function saveGroupMode(storage: StorageLike | null, mode: GroupMode): void {
  try {
    if (mode === "none") storage?.removeItem(GROUP_KEY);
    else storage?.setItem(GROUP_KEY, mode);
  } catch {
    /* blocked storage: the choice lasts until the page is left */
  }
}
