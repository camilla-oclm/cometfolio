import { describe, expect, it } from "vitest";

import { DARK_TOKENS } from "./chartTheme";
import { readFileSync } from "node:fs";


/* The pair test: every text/background pair of the two themes, read straight
 * from the tokens in styles.css, must meet WCAG AA: 4.5:1 for text, 3:1 for
 * large text, UI components and graphical objects that carry meaning (the
 * gain/loss colours, chart lines, focus rings, input borders).
 */

function block(selector: string): Record<string, string> {
  const start = css.indexOf(selector + " {");
  expect(start, selector).toBeGreaterThanOrEqual(0);
  const end = css.indexOf("\n}\n", start);
  const out: Record<string, string> = {};
  for (const m of css.slice(start, end).matchAll(/--([\w-]+):\s*([^;]+);/g)) out[m[1]] = m[2].trim().replace(/\s+/g, " ");
  return out;
}

const css = readFileSync(new URL("./styles.css", import.meta.url), "utf8");

const dark = block(":root");
const light = { ...dark, ...block(':root[data-theme="light"]') };
const THEMES = { dark, light } as const;

type RGBA = [number, number, number, number];

function parse(v: string): RGBA {
  const hex = /^#([0-9a-f]{3,8})$/i.exec(v);
  if (hex) {
    let h = hex[1];
    if (h.length === 3) h = [...h].map((c) => c + c).join("");
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16), h.length === 8 ? parseInt(h.slice(6), 16) / 255 : 1];
  }
  const rgb = /^rgba?\(([^)]+)\)$/.exec(v);
  if (rgb) {
    const p = rgb[1].split(",").map((x) => parseFloat(x));
    return [p[0], p[1], p[2], p[3] ?? 1];
  }
  if (v === "transparent") return [0, 0, 0, 0];
  throw new Error("cannot parse colour: " + v);
}

function over(fg: RGBA, bg: RGBA): RGBA {
  const a = fg[3];
  return [0, 1, 2].map((i) => fg[i] * a + bg[i] * (1 - a)).concat(1) as RGBA;
}

function lum([r, g, b]: RGBA): number {
  const f = (c: number) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}

export function ratio(a: RGBA, b: RGBA): number {
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** A token as it lands on a surface: a translucent colour (a soft tint) is
 * composited over `surface`; "a+b" means the tint b over the surface a. */
function resolveOn(t: Record<string, string>, spec: string, surface: string): RGBA {
  if (spec.includes("+")) {
    const [base, tint] = spec.split("+");
    return over(parse(t[tint]), resolveOn(t, base, surface));
  }
  const c = parse(t[spec]);
  return c[3] === 1 ? c : over(c, resolveOn(t, surface, "bg"));
}

const TEXT = 4.5;
const GRAPHIC = 3;
const SURFACES = ["bg", "panel", "panel-2", "raised"];

interface Pair { fg: string; bg: string; min: number; what: string }
const pairs: Pair[] = [];
const add = (fgs: string[], bgs: string[], min: number, what: string) =>
  fgs.forEach((fg) => bgs.forEach((bg) => pairs.push({ fg, bg, min, what })));

add(["text", "muted"], SURFACES, TEXT, "body and muted text");
add(["faint"], ["bg", "panel", "panel-2"], TEXT, "faint text (placeholders, footers, small labels)");
add(["accent-2"], SURFACES, TEXT, "links and active labels");
add(["green", "red", "amber"], ["bg", "panel", "panel-2"], TEXT, "gain, loss and warning text");
add(["accent-2"], ["panel+accent-soft", "panel-2+accent-soft"], TEXT, "accent tags");
add(["green"], ["panel+green-soft"], TEXT, "green tag / notice");
add(["red"], ["panel+red-soft"], TEXT, "red tag / notice");
add(["amber"], ["panel+amber-soft"], TEXT, "amber tag / notice");
add(["text"], ["panel+amber-soft", "panel+red-soft"], TEXT, "text inside the amber and red notices");
add(["cal-macro-ink"], ["panel-2+cal-macro-soft"], TEXT, "calendar tag, macro");
add(["cal-advisor-ink"], ["panel-2+cal-advisor-soft"], TEXT, "calendar tag, advisor");
add(["on-accent"], ["btn-a", "btn-b", "badge-red"], TEXT, "button and badge text");
add(["st-run", "st-ok", "st-warn", "st-err", "st-ai"], ["panel", "panel-2"], TEXT, "job status text");
add(["border-strong"], ["panel", "bg"], GRAPHIC, "input and button borders");
add(["accent"], ["bg", "panel", "panel-2"], GRAPHIC, "focus ring");
add(["green", "red"], ["panel"], GRAPHIC, "gain/loss as graphics (chart lines, bars, candles)");
add(["chart-accent", "chart-accent-2", "chart-warm", "chart-ref-green"], ["panel"], GRAPHIC, "chart lines");
add(["cat-1", "cat-2", "cat-3", "cat-4", "cat-5", "cat-6", "cat-7", "cat-8"], ["panel"], GRAPHIC, "categorical chart colours");
add(["cal-macro", "cal-advisor"], ["panel-2"], GRAPHIC, "calendar dots");

const key = (th: string, p: Pair) => `${th}: ${p.fg} on ${p.bg}`;
const results = (["dark", "light"] as const).flatMap((th) =>
  pairs.map((p) => {
    const t = THEMES[th];
    const bgc = resolveOn(t, p.bg, "panel");
    const fgc = over(parse(t[p.fg]), bgc);
    return { th, ...p, ratio: ratio(fgc, bgc), key: key(th, p) };
  }),
);

describe("contrast of every text/background pair (WCAG AA)", () => {
  it("light meets the bar on every pair", () => {
    const bad = results.filter((r) => r.th === "light" && r.ratio < r.min).map((r) => `${r.key} ${r.ratio.toFixed(2)} < ${r.min}`);
    expect(bad).toEqual([]);
  });

  it("dark meets the bar on every pair (no exemption list)", () => {
    const bad = results.filter((r) => r.th === "dark" && r.ratio < r.min).map((r) => `${r.key} ${r.ratio.toFixed(2)} < ${r.min}`);
    expect(bad).toEqual([]);
  });
});

describe("the token sets", () => {
  it("light redefines only names the dark set has, and every colour token parses", () => {
    const names = Object.keys(block(':root[data-theme="light"]'));
    expect(names.filter((n) => !(n in dark))).toEqual([]);
    for (const th of [dark, light]) {
      for (const [n, v] of Object.entries(th)) {
        if (/^(r-|ease|shadow|btn-shadow|color-scheme)/.test(n)) continue;
        expect(() => parse(v), n).not.toThrow();
      }
    }
  });

  it("the light set redefines every colour token (nothing falls through from dark by accident)", () => {
    const lightOnly = block(':root[data-theme="light"]');
    const same = Object.keys(dark).filter(
      (n) => !/^(r-|ease|color-scheme|on-accent)/.test(n) && lightOnly[n] === undefined,
    );
    expect(same).toEqual([]);
  });

  it("DARK_TOKENS (the chart fallback) is the :root block of styles.css", () => {
    for (const [name, value] of Object.entries(DARK_TOKENS)) {
      expect(dark[name], name).toBe(value);
    }
  });
});
