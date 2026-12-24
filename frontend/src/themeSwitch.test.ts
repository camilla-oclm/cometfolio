import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { DARK_TOKENS, DOWN, INK, UP, resolveChartColors, readToken, sliceColor } from "./chartTheme";
import {
  THEME_KEY,
  THEME_META,
  applyTheme,
  currentChoice,
  installTheme,
  readChoice,
  resolve,
  setChoice,
  subscribeTheme,
  themeVersion,
} from "./theme";

/** A page with a <html>, a theme-color meta, a storage and a system setting
 * that the test can flip. */
function stubPage(opts: { stored?: string; storageBlocked?: boolean; systemLight?: boolean } = {}) {
  const attrs: Record<string, string> = {};
  const meta: Record<string, string> = { content: "#0d1117" };
  const store = new Map<string, string>();
  if (opts.stored) store.set(THEME_KEY, opts.stored);
  const blocked = () => {
    throw new Error("SecurityError");
  };
  const mql = {
    matches: !!opts.systemLight,
    handlers: [] as (() => void)[],
    addEventListener(_: string, h: () => void) {
      this.handlers.push(h);
    },
  };
  const style: { colorScheme?: string } = {};
  const g = globalThis as Record<string, unknown>;
  g.document = {
    documentElement: { setAttribute: (k: string, v: string) => (attrs[k] = v), style },
    querySelector: () => ({ setAttribute: (_: string, v: string) => (meta.content = v) }),
  };
  g.localStorage = opts.storageBlocked
    ? { getItem: blocked, setItem: blocked }
    : { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, v) };
  g.matchMedia = () => mql;
  const winHandlers: Record<string, (e: unknown) => void> = {};
  g.addEventListener = (n: string, h: (e: unknown) => void) => (winHandlers[n] = h);
  return { attrs, meta, store, mql, style, winHandlers, flip(light: boolean) {
    mql.matches = light;
    mql.handlers.forEach((h) => h());
  } };
}

beforeEach(() => {
  setChoice("system"); // reset the module's in-memory fallback
});
afterEach(() => {
  for (const k of ["document", "localStorage", "matchMedia", "addEventListener"]) delete (globalThis as Record<string, unknown>)[k];
});

describe("the choice", () => {
  it("defaults to system, and ignores a stored value it does not know", () => {
    stubPage();
    expect(readChoice()).toBe("system");
    stubPage({ stored: "purple" });
    expect(readChoice()).toBe("system");
    stubPage({ stored: "light" });
    expect(readChoice()).toBe("light");
  });

  it("a blocked storage does not break anything: system, and the switch still works for this tab", () => {
    const page = stubPage({ storageBlocked: true, systemLight: false });
    expect(readChoice()).toBe("system");
    expect(() => setChoice("light")).not.toThrow();
    expect(currentChoice()).toBe("light");
    expect(page.attrs["data-theme"]).toBe("light");
  });

  it("no storage and no matchMedia at all falls back to dark", () => {
    (globalThis as Record<string, unknown>).document = undefined;
    expect(readChoice()).toBe("system");
    expect(resolve("system")).toBe("dark");
  });

  it("system resolves from prefers-color-scheme; light and dark ignore it", () => {
    stubPage({ systemLight: true });
    expect(resolve("system")).toBe("light");
    expect(resolve("dark")).toBe("dark");
    stubPage({ systemLight: false });
    expect(resolve("system")).toBe("dark");
    expect(resolve("light")).toBe("light");
  });
});

describe("applying it", () => {
  it("writes data-theme, color-scheme and the browser-bar colour on <html>", () => {
    const page = stubPage({ systemLight: true });
    expect(applyTheme("system")).toBe("light");
    expect(page.attrs["data-theme"]).toBe("light");
    expect(page.style.colorScheme).toBe("light");
    expect(page.meta.content).toBe(THEME_META.light);
    applyTheme("dark");
    expect(page.attrs["data-theme"]).toBe("dark");
    expect(page.meta.content).toBe(THEME_META.dark);
  });

  it("setChoice stores the choice and signals the change (the charts' redraw trigger)", () => {
    const page = stubPage();
    const seen = vi.fn();
    const off = subscribeTheme(seen);
    const v0 = themeVersion();
    setChoice("light");
    expect(page.store.get(THEME_KEY)).toBe("light");
    expect(seen).toHaveBeenCalledTimes(1);
    expect(themeVersion()).toBe(v0 + 1);
    off();
    setChoice("dark");
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it("on system, a change of the device setting re-applies and signals; on a fixed choice it does not", () => {
    const page = stubPage({ systemLight: false });
    installTheme();
    expect(page.attrs["data-theme"]).toBe("dark");
    const seen = vi.fn();
    subscribeTheme(seen);
    page.flip(true);
    expect(page.attrs["data-theme"]).toBe("light");
    expect(seen).toHaveBeenCalledTimes(1);
    setChoice("dark");
    seen.mockClear();
    page.flip(false);
    page.flip(true);
    expect(page.attrs["data-theme"]).toBe("dark");
    expect(seen).not.toHaveBeenCalled();
  });
});

describe("chart colours follow the theme", () => {
  it("every colour in chartTheme is a token reference the wrapper can resolve", () => {
    for (const c of [UP, DOWN, INK, sliceColor(0), sliceColor(9)]) expect(c).toMatch(/^var\(--[\w-]+\)$/);
    expect(sliceColor(9)).toBe("var(--cat-2-dim)");
    for (const name of [UP, DOWN, INK].map((v) => v.slice(6, -1))) expect(name).toBeTruthy();
  });

  it("resolveChartColors swaps every var() deep inside an option, leaves the rest and does not mutate", () => {
    const grad = new (class G {})();
    const option = {
      backgroundColor: "var(--panel)",
      xAxis: { axisLabel: { color: INK, formatter: () => "x" } },
      series: [
        { type: "line", data: [1, 2, 3], lineStyle: { color: UP, width: 2 } },
        { type: "bar", data: [{ value: 1, itemStyle: { color: "var(--chart-up-soft)" } }], grad },
      ],
      note: "plain text",
    };
    const read = (n: string) => ({ panel: "#fff", text: "#111", green: "#0a0", "chart-up-soft": "rgba(0,170,0,.4)" })[n] ?? "";
    const out = resolveChartColors(option, read);
    expect(out.backgroundColor).toBe("#fff");
    expect(out.xAxis.axisLabel.color).toBe("#111");
    expect(out.xAxis.axisLabel.formatter).toBe(option.xAxis.axisLabel.formatter);
    expect(out.series[0].lineStyle).toEqual({ color: "#0a0", width: 2 });
    expect((out.series[1] as { data: { itemStyle: { color: string } }[] }).data[0].itemStyle.color).toBe("rgba(0,170,0,.4)");
    expect((out.series[1] as { grad: unknown }).grad).toBe(grad);
    expect(out.series[0].data).toBe(option.series[0].data);
    expect(option.backgroundColor).toBe("var(--panel)");
  });

  it("readToken reads the computed value from <html> (per theme) and falls back to dark with no document", () => {
    expect(readToken("green")).toBe(DARK_TOKENS.green);
    const theme = { v: "#0b7a4f" };
    (globalThis as Record<string, unknown>).document = { documentElement: {} };
    (globalThis as Record<string, unknown>).getComputedStyle = () => ({ getPropertyValue: (n: string) => (n === "--green" ? ` ${theme.v}` : "") });
    expect(readToken("green")).toBe("#0b7a4f");
    theme.v = "#34c98b";
    expect(readToken("green")).toBe("#34c98b");
    expect(readToken("text")).toBe(DARK_TOKENS.text); // not defined on the page: the dark value
    delete (globalThis as Record<string, unknown>).getComputedStyle;
  });

  it("the same option resolves to different colours when the theme's tokens change", () => {
    const option = { series: [{ type: "line", lineStyle: { color: UP } }] };
    const light = resolveChartColors(option, () => "#0b7a4f");
    const dark = resolveChartColors(option, () => "#34c98b");
    expect(light.series[0].lineStyle.color).not.toBe(dark.series[0].lineStyle.color);
  });
});
