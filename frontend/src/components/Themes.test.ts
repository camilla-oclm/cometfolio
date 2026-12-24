import { describe, expect, it } from "vitest";

import type { Theme, ThemeExposure } from "../api/client";
import { THEME_COLORS, themeColor } from "../format";
import {
  effectiveFilter,
  filterCounts,
  headlineTheme,
  matchesThemeFilter,
  parseStoredFilter,
  themesByTicker,
} from "./Themes";
import { parseCap } from "./ThemesCard";

const theme = (id: number, name: string, tickers: string[]): Theme => ({
  id,
  name,
  cap_pct: null,
  color: id - 1,
  tickers,
});

const exposure = (id: number, pct: number, cap_pct: number | null): ThemeExposure => ({
  id,
  name: `t${id}`,
  color: 0,
  pct,
  cap_pct,
  tickers: [],
  unpriced: [],
  unmatched: [],
});

const themes = [theme(1, "Space", ["DELTA.MI", "ACME.DE"]), theme(2, "Nuclear", ["URNM"])];
const byTicker = themesByTicker(themes);

describe("theme filter", () => {
  it("maps each ticker to its theme", () => {
    expect(byTicker.get("ACME.DE")?.name).toBe("Space");
    expect(byTicker.get("GAMMA")).toBeUndefined();
  });

  it("matches All, one theme, or the names with no theme", () => {
    expect(matchesThemeFilter("GAMMA", byTicker, "all")).toBe(true);
    expect(matchesThemeFilter("URNM", byTicker, 2)).toBe(true);
    expect(matchesThemeFilter("URNM", byTicker, 1)).toBe(false);
    expect(matchesThemeFilter("GAMMA", byTicker, "none")).toBe(true);
    expect(matchesThemeFilter("URNM", byTicker, "none")).toBe(false);
  });

  it("counts the pills from the rows shown", () => {
    const c = filterCounts(["DELTA.MI", "ACME.DE", "URNM", "GAMMA", "ZETA"], byTicker);
    expect(c.all).toBe(5);
    expect(c.none).toBe(2);
    expect(c.byId.get(1)).toBe(2);
    expect(c.byId.get(2)).toBe(1);
  });

  it("reads a remembered filter, and one naming a deleted theme as All", () => {
    expect(parseStoredFilter(null)).toBe("all");
    expect(parseStoredFilter("all")).toBe("all");
    expect(parseStoredFilter("none")).toBe("none");
    expect(parseStoredFilter("2")).toBe(2);
    expect(parseStoredFilter("junk")).toBe("all");
    expect(parseStoredFilter("-3")).toBe("all");
    expect(effectiveFilter(2, themes)).toBe(2);
    expect(effectiveFilter(9, themes)).toBe("all");
    expect(effectiveFilter("none", themes)).toBe("none");
  });
});

describe("headlineTheme (the Dashboard tile)", () => {
  it("picks the capped theme nearest or furthest over its cap", () => {
    // 54/70 = 0.77 vs 9/10 = 0.9: the small theme is closer to its cap.
    expect(headlineTheme([exposure(1, 54, 70), exposure(2, 9, 10)])?.id).toBe(2);
    expect(headlineTheme([exposure(1, 80, 70), exposure(2, 9, 10)])?.id).toBe(1);
    // An uncapped theme never wins over a capped one.
    expect(headlineTheme([exposure(1, 90, null), exposure(2, 5, 50)])?.id).toBe(2);
  });

  it("falls back to the largest theme when nothing has a cap", () => {
    expect(headlineTheme([exposure(1, 12, null), exposure(2, 30, null)])?.id).toBe(2);
    expect(headlineTheme([])).toBeNull();
  });
});

describe("parseCap (Settings → Themes)", () => {
  it("reads a percent, empty as no cap, and refuses the rest", () => {
    expect(parseCap("70")).toBe(70);
    expect(parseCap(" 55.5 % ")).toBe(55.5);
    expect(parseCap("")).toBeNull();
    expect(parseCap("0")).toBeUndefined();
    expect(parseCap("101")).toBeUndefined();
    expect(parseCap("abc")).toBeUndefined();
  });
});

describe("themeColor", () => {
  it("wraps the stored slot onto the palette", () => {
    expect(themeColor(0)).toBe(THEME_COLORS[0]);
    expect(themeColor(THEME_COLORS.length + 1)).toBe(THEME_COLORS[1]);
    expect(themeColor(null)).toBe(THEME_COLORS[0]);
    expect(themeColor(-1)).toBe(THEME_COLORS[THEME_COLORS.length - 1]);
  });
});
