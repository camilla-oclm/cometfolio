import { FormEvent, ReactNode, useMemo, useState } from "react";
import { api, Theme, ThemeExposure } from "../api/client";
import { themeColor } from "../format";
import { useFetch } from "../hooks/useFetch";

/** The investor's themes (2026-11-01): named cross-sector groupings with
 * an optional cap, at most one per ticker. Replaces the single risk
 * cluster typed into Settings — a ticker's theme is set from its own row
 * (Watchlist, Portfolio) and shows as a chip under the ticker. */

export type ThemeFilterValue = "all" | "none" | number;

export function themesByTicker(themes: Theme[]): Map<string, Theme> {
  const out = new Map<string, Theme>();
  for (const t of themes) for (const ticker of t.tickers) out.set(ticker, t);
  return out;
}

export interface ThemesState {
  themes: Theme[];
  byTicker: Map<string, Theme>;
  error: string | null;
  reload: () => void;
}

/** The theme list, fetched once per page, with a ticker -> theme map. */
export function useThemes(): ThemesState {
  const fetched = useFetch(() => api.themes(), []);
  const byTicker = useMemo(() => themesByTicker(fetched.data ?? []), [fetched.data]);
  return {
    themes: fetched.data ?? [],
    byTicker,
    error: fetched.error,
    reload: fetched.reload,
  };
}

export function matchesThemeFilter(
  ticker: string,
  byTicker: Map<string, Theme>,
  value: ThemeFilterValue
): boolean {
  if (value === "all") return true;
  const theme = byTicker.get(ticker);
  if (value === "none") return !theme;
  return theme?.id === value;
}

/** A remembered filter naming a theme that is gone reads as All. */
export function effectiveFilter(value: ThemeFilterValue, themes: Theme[]): ThemeFilterValue {
  if (typeof value === "number" && !themes.some((t) => t.id === value)) return "all";
  return value;
}

export function filterCounts(
  tickers: string[],
  byTicker: Map<string, Theme>
): { all: number; none: number; byId: Map<number, number> } {
  const byId = new Map<number, number>();
  let none = 0;
  for (const ticker of tickers) {
    const theme = byTicker.get(ticker);
    if (theme) byId.set(theme.id, (byId.get(theme.id) ?? 0) + 1);
    else none += 1;
  }
  return { all: tickers.length, none, byId };
}

/** The Dashboard tile's theme: the capped theme nearest its cap (or
 * furthest over it); with no cap anywhere, the largest theme. */
export function headlineTheme(themes: ThemeExposure[]): ThemeExposure | null {
  const capped = themes.filter((t) => t.cap_pct != null && t.cap_pct > 0);
  if (capped.length) {
    return capped.reduce((best, t) =>
      t.pct / (t.cap_pct as number) > best.pct / (best.cap_pct as number) ? t : best
    );
  }
  return themes.length ? themes.reduce((best, t) => (t.pct > best.pct ? t : best)) : null;
}

/** The Watchlist's theme filter, remembered per browser (a convenience:
 * blocked storage just means it isn't remembered). */
const FILTER_KEY = "watchlist.themeFilter";

export function parseStoredFilter(raw: string | null): ThemeFilterValue {
  if (raw === "none") return "none";
  const n = Number(raw);
  return raw && Number.isInteger(n) && n > 0 ? n : "all";
}

export function useStoredThemeFilter(): [ThemeFilterValue, (v: ThemeFilterValue) => void] {
  const [value, setValue] = useState<ThemeFilterValue>(() => {
    try {
      return parseStoredFilter(window.localStorage.getItem(FILTER_KEY));
    } catch {
      return "all";
    }
  });
  function set(v: ThemeFilterValue) {
    setValue(v);
    try {
      window.localStorage.setItem(FILTER_KEY, String(v));
    } catch {
      /* private window / blocked storage: the filter just isn't remembered */
    }
  }
  return [value, set];
}

export function ThemeDot({ color }: { color: number }) {
  return <span className="theme-dot" style={{ background: themeColor(color) }} />;
}

/** A theme's coloured dot and name; the name is cut with an ellipsis when
 * long (the full name is the tooltip). */
export function ThemeChip({ theme }: { theme: Pick<Theme, "name" | "color"> }) {
  return (
    <span className="theme-chip" title={`Theme: ${theme.name}`}>
      <ThemeDot color={theme.color} />
      <span className="theme-name">{theme.name}</span>
    </span>
  );
}

/** Filter pills over a table: All · each theme · No theme, with counts. */
export function ThemeFilter({
  themes,
  tickers,
  byTicker,
  value,
  onChange,
}: {
  themes: Theme[];
  tickers: string[];
  byTicker: Map<string, Theme>;
  value: ThemeFilterValue;
  onChange: (v: ThemeFilterValue) => void;
}) {
  const counts = filterCounts(tickers, byTicker);
  const pill = (key: string, v: ThemeFilterValue, label: ReactNode, n: number) => (
    <button
      key={key}
      type="button"
      className={"ghost" + (value === v ? " active" : "")}
      aria-pressed={value === v}
      onClick={() => onChange(v)}
    >
      {label}
      <span className="count">{n}</span>
    </button>
  );
  return (
    <div className="theme-pills" role="group" aria-label="Filter by theme">
      {pill("all", "all", "All", counts.all)}
      {themes
        .filter((t) => counts.byId.get(t.id))
        .map((t) =>
          pill(
            String(t.id),
            t.id,
            <>
              <ThemeDot color={t.color} />
              <span className="theme-name">{t.name}</span>
            </>,
            counts.byId.get(t.id) ?? 0
          )
        )}
      {counts.none > 0 && pill("none", "none", "No theme", counts.none)}
    </div>
  );
}

const NEW = "__new";

/** The ticker's theme as a select: No theme · your themes · New theme….
 * Picking one saves at once (a ticker is in at most one theme, so picking
 * moves it). "New theme…" opens a name field and creates the theme with
 * this ticker in it. Clicks never reach the row (rows open Research). */
export function ThemePicker({
  ticker,
  themes,
  onChanged,
  onError,
}: {
  ticker: string;
  themes: Theme[];
  onChanged: () => void;
  onError: (msg: string | null) => void;
}) {
  const current = themes.find((t) => t.tickers.includes(ticker));
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);

  async function run(fn: () => Promise<unknown>) {
    setBusy(true);
    try {
      await fn();
      onError(null);
      onChanged();
      return true;
    } catch (err) {
      onError((err as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function pick(value: string) {
    if (value === NEW) {
      setCreating(true);
      return;
    }
    await run(() => api.assignTheme(ticker, value ? Number(value) : null));
  }

  async function create(e: FormEvent) {
    e.preventDefault();
    e.stopPropagation();
    if (!name.trim()) return;
    if (await run(() => api.createTheme({ name: name.trim(), tickers: [ticker] }))) {
      setCreating(false);
      setName("");
    }
  }

  if (creating) {
    return (
      <form className="theme-new" onSubmit={create} onClick={(e) => e.stopPropagation()}>
        <input
          autoFocus
          maxLength={60}
          placeholder="New theme name"
          aria-label={`New theme for ${ticker}`}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <button type="submit" disabled={busy || !name.trim()}>
          {busy ? "…" : "Add"}
        </button>
        <button type="button" className="ghost" onClick={() => setCreating(false)}>
          Cancel
        </button>
      </form>
    );
  }
  return (
    <span className="theme-picker" onClick={(e) => e.stopPropagation()}>
      {current && <ThemeDot color={current.color} />}
      <select
        aria-label={`Theme for ${ticker}`}
        value={current ? String(current.id) : ""}
        disabled={busy}
        onChange={(e) => void pick(e.target.value)}
      >
        <option value="">No theme</option>
        {themes.map((t) => (
          <option key={t.id} value={String(t.id)}>
            {t.name}
          </option>
        ))}
        <option value={NEW}>＋ New theme…</option>
      </select>
    </span>
  );
}
