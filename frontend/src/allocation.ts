import { CATEGORICAL } from "./chartTheme";
import { themeColor } from "./format";

export interface AllocationRow {
  label: string;
  pct: number;
  color: string;
}

interface AllocationSource {
  themes: { id: number; name: string; color: number; pct: number }[];
  unthemed_pct: number;
  sectors: { label: string; pct: number }[];
}

/** The rows of the Dashboard's Allocation panel (2026-11-14 review F10), from
 * what the Risk report already carries: by theme when the investor has
 * themes (the part in no theme as its own last row), else by sector. */
export function allocationRows(r: AllocationSource): { by: "theme" | "sector"; rows: AllocationRow[] } {
  if (r.themes.length > 0) {
    const rows: AllocationRow[] = r.themes.map((t) => ({ label: t.name, pct: t.pct, color: themeColor(t.color) }));
    if (r.unthemed_pct > 0) rows.push({ label: "No theme", pct: r.unthemed_pct, color: "var(--faint)" });
    return { by: "theme", rows };
  }
  return {
    by: "sector",
    rows: r.sectors.map((s, i) => ({ label: s.label, pct: s.pct, color: CATEGORICAL[i % CATEGORICAL.length] })),
  };
}
