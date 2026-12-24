/** One chart theme for the whole app, for both colour themes.
 *
 * Charts render to canvas and can't read CSS custom properties. So every
 * colour here is a `var(--token)` string (the tokens live in styles.css, one
 * set per theme) and the Chart wrapper swaps each one for its computed value
 * just before ECharts gets the option (resolveChartColors, via
 * getComputedStyle; the same step gives every chart the app's font, legend
 * and tooltip: houseStyle). When the theme changes the wrapper resolves again and
 * redraws. The same strings also work in tooltip HTML and in CSS. The
 * categorical order is VALIDATED (dataviz six checks: lightness band, chroma
 * floor, CVD + normal-vision separation, contrast) against the panel surface
 * - don't reorder or insert hues without re-running the validator; the light
 * set keeps each hue and only darkens it to stay 3:1 on the white panel
 * (theme.test.ts checks both). */

const tok = (name: string) => `var(--${name})`;

/** Validated 8-hue categorical order (adjacent-pair safe on this surface). */
export const CATEGORICAL = [1, 2, 3, 4, 5, 6, 7, 8].map((n) => tok(`cat-${n}`));

/** Slice color for rank i: the validated wheel, then a dimmed second turn.
 * Past 8, identity rides the direct labels (every slice is labeled) and the
 * 2px surface gaps — the dimmed repeat only separates neighbors. */
export function sliceColor(i: number): string {
  const n = (i % CATEGORICAL.length) + 1;
  return tok(i < CATEGORICAL.length ? `cat-${n}` : `cat-${n}-dim`);
}

/* semantic + brand series colors (styles.css tokens) */
export const ACCENT = tok("chart-accent"); // the portfolio's own line
export const ACCENT_2 = tok("chart-accent-2");
export const ACCENT_AREA = tok("chart-accent-area");
export const UP = tok("green");
export const DOWN = tok("red");
export const UP_SOFT = tok("chart-up-soft");
export const DOWN_SOFT = tok("chart-down-soft");
export const WARM = tok("chart-warm"); // benchmarks, targets, secondary series

/* surfaces & ink */
export const SURFACE = tok("panel");
export const SURFACE_2 = tok("panel-2");
export const INK = tok("text");
export const INK_MUTED = tok("muted");
export const LINE = tok("chart-line"); // axis lines, tooltip borders
export const GRID = tok("chart-grid"); // recessive split lines
export const FAINT_LINE = tok("chart-faint"); // reference/band lines inside the plot
/** Two one-off colours: the Risk drawdown area, the Dashboard reference line. */
export const RISK_AREA = tok("chart-risk-area");
export const REF_GREEN = tok("chart-ref-green");

/** The dark values of every token a chart can use: what resolveChartColors
 * falls back to where there is no document (tests, server rendering).
 * theme.test.ts keeps this equal to the :root block in styles.css. */
export const DARK_TOKENS: Record<string, string> = {
  panel: "#131313", "panel-2": "#1a1a1a", text: "#ededed", muted: "#a3a3a3",
  green: "#3dbb7d", red: "#f0665f",
  "chart-accent": "#2fb4de", "chart-accent-2": "#7fd3ee", "chart-accent-area": "rgba(47, 180, 222, 0.07)",
  "chart-up-soft": "rgba(61, 187, 125, 0.5)", "chart-down-soft": "rgba(240, 102, 95, 0.5)",
  "chart-warm": "#b3935c", "chart-line": "#3a3a3a", "chart-grid": "#222222", "chart-faint": "#5c5c5c",
  "chart-risk-area": "rgba(240, 102, 95, 0.16)", "chart-ref-green": "#c4c4c4",
  "cat-1": "#3987e5", "cat-2": "#d95926", "cat-3": "#199e70", "cat-4": "#c98500",
  "cat-5": "#d55181", "cat-6": "#008300", "cat-7": "#9085e9", "cat-8": "#e66767",
  "cat-1-dim": "#3987e599", "cat-2-dim": "#d9592699", "cat-3-dim": "#199e7099", "cat-4-dim": "#c9850099",
  "cat-5-dim": "#d5518199", "cat-6-dim": "#00830099", "cat-7-dim": "#9085e999", "cat-8-dim": "#e6676799",
};

/** The computed value of a CSS token on <html> for the theme now on; the dark
 * value when there is no document or the token is not defined. */
export function readToken(name: string): string {
  try {
    if (typeof document !== "undefined") {
      const got = getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
      if (got) return got;
    }
  } catch {
    /* fall through to the dark value */
  }
  return DARK_TOKENS[name] ?? "";
}

const TOKEN_REF = /var\(--([\w-]+)\)/g;

/** A copy of an ECharts option with every `var(--token)` string replaced by
 * the token's value (plain objects and arrays only; class instances such as
 * echarts gradients are left alone). `read` is injectable for tests. */
export function resolveChartColors<T>(option: T, read: (name: string) => string = readToken): T {
  const cache = new Map<string, string>();
  const lookup = (name: string) => {
    let got = cache.get(name);
    if (got === undefined) {
      got = read(name);
      cache.set(name, got);
    }
    return got;
  };
  const walk = (x: unknown): unknown => {
    if (typeof x === "string") {
      return x.includes("var(--") ? x.replace(TOKEN_REF, (m, n: string) => lookup(n) || m) : x;
    }
    if (Array.isArray(x)) {
      if (x.length > 0 && typeof x[0] === "number") return x; // a numeric series: nothing to swap
      return x.map(walk);
    }
    if (x !== null && typeof x === "object") {
      const proto = Object.getPrototypeOf(x);
      if (proto !== Object.prototype && proto !== null) return x;
      const out: Record<string, unknown> = {};
      for (const [k, val] of Object.entries(x)) out[k] = walk(val);
      return out;
    }
    return x;
  };
  return walk(houseStyle(option)) as T;
}

type Dict = Record<string, unknown>;

const isDict = (x: unknown): x is Dict => x !== null && typeof x === "object" && !Array.isArray(x);

/** The app's look on every chart, wherever its option leaves room: the app's
 * font (a canvas does not inherit the page's; "semi-condensed" is a legal word
 * in a canvas font and picks the same width as the text around it), a flat
 * legend swatch instead of a line with a white dot, a plain dot under the
 * mouse, a quiet tooltip and zoom bar. What an option sets itself stays. */
function houseStyle(option: unknown): unknown {
  if (!isDict(option)) return option;
  const out: Dict = {
    ...option,
    textStyle: { fontFamily: CHART_FONT, fontStyle: "semi-condensed", ...(option.textStyle as Dict) },
  };
  if (isDict(option.legend)) {
    out.legend = {
      itemWidth: 16,
      itemHeight: 3,
      itemGap: 18,
      inactiveColor: FAINT_LINE,
      pageIconColor: INK_MUTED,
      pageIconInactiveColor: LINE,
      pageTextStyle: { color: INK_MUTED },
      ...option.legend,
    };
  }
  if (isDict(option.tooltip)) {
    out.tooltip = {
      borderRadius: 2,
      padding: [6, 10],
      extraCssText: "box-shadow: var(--shadow-pop); font-variant-numeric: tabular-nums;",
      ...option.tooltip,
      axisPointer: { lineStyle: { color: FAINT_LINE, type: "solid" }, ...(option.tooltip.axisPointer as Dict) },
    };
  }
  if (Array.isArray(option.series)) {
    out.series = option.series.map((s: unknown) =>
      isDict(s) && s.type === "line" ? { symbol: "circle", symbolSize: 5, ...s } : s,
    );
  }
  if (Array.isArray(option.dataZoom)) {
    out.dataZoom = option.dataZoom.map((z: unknown) => (isDict(z) && z.type === "slider" ? { ...ZOOM_BAR, ...z } : z));
  }
  return out;
}

/** The same chart for a phone's width: a smaller legend, on one line that
 * scrolls when it is too long (it used to wrap onto the plot). Four or more
 * names wrap onto a second line, in the room the chart keeps for it; a chart
 * with several panes is given that room here. A zoomable chart no longer
 * takes the finger's drag: it belongs to the page, which could not be
 * scrolled over the chart (pinching and the slider still zoom). */
export function phoneOption(given: Dict): Dict {
  const option = Array.isArray(given.dataZoom)
    ? {
        ...given,
        dataZoom: (given.dataZoom as Dict[]).map((z) =>
          z.type === "inside" ? { ...z, moveOnMouseMove: false, preventDefaultMouseMove: false } : z,
        ),
      }
    : given;
  const legend = option.legend as Dict | undefined;
  if (!legend || Array.isArray(legend)) return option;
  const small = {
    ...legend,
    itemWidth: 14,
    itemHeight: 3,
    itemGap: 12,
    textStyle: { ...(legend.textStyle as Dict), fontSize: 11 },
  };
  const { grid } = option;
  if (Array.isArray(grid)) {
    const [first, ...rest] = grid as Dict[];
    return { ...option, legend: small, grid: [{ ...first, top: Number(first.top) + 14 }, ...rest] };
  }
  const box = grid as Dict | undefined;
  const top = Number(box?.top);
  const names = Array.isArray(option.series) ? option.series.length : 1;
  if (top >= 50 && names > 3) return { ...option, legend: small };
  return {
    ...option,
    legend: { ...small, type: "scroll", pageIconSize: 10 },
    ...(top >= 50 ? { grid: { ...box, top: 36 } } : {}),
  };
}

/* ready-made ECharts fragments */
export const TOOLTIP = {
  backgroundColor: SURFACE_2,
  borderColor: LINE,
  textStyle: { color: INK, fontSize: 12 },
};

export const AXIS = {
  axisLine: { lineStyle: { color: LINE } },
  axisLabel: { color: INK_MUTED },
};

export const SPLIT_LINE = { lineStyle: { color: GRID } };

/** The font look.css gives the page. */
export const CHART_FONT = "'Archivo Variable', 'Arial Narrow', Arial, sans-serif";

const ZOOM_BAR = {
  borderColor: LINE,
  fillerColor: ACCENT_AREA,
  dataBackground: { lineStyle: { color: FAINT_LINE, width: 1 }, areaStyle: { color: GRID, opacity: 1 } },
  selectedDataBackground: { lineStyle: { color: ACCENT, width: 1 }, areaStyle: { color: ACCENT_AREA, opacity: 1 } },
  handleStyle: { color: SURFACE_2, borderColor: INK_MUTED },
  moveHandleStyle: { color: LINE, opacity: 1 },
  textStyle: { color: INK_MUTED },
};

/** axisLabel for a category x axis of dates. ECharts centres every label
 * on its tick, so whichever date its auto interval landed nearest the right
 * edge hung half its width past the grid and the canvas cut it to
 * "2026-09-0" (the dashboard at 390, the News mood chart at 1280).
 * showMaxLabel always draws the LAST category and alignMaxLabel anchors it
 * to its tick, inside the plot at any width and without widening the
 * margins. ECharts then hides only the max label's immediate neighbour
 * when the two intersect (its min/max-label check is pairwise), which
 * left the next label back touching it; hideOverlap adds the global pass,
 * 8 px apart at least (minMargin, read for axis labels too), and on a tie
 * drops the later label — the max one. So the axis ends on its true last
 * date whenever that fits, otherwise on the last auto label that does;
 * never a clipped or colliding one (swept 5..330 points at the pages'
 * widths and grids: 0 clipped, 0 touching, last date shown 85%). The first
 * label has the y-axis gutter to spill into and is left alone. */
export const X_LABEL = {
  color: INK_MUTED,
  showMaxLabel: true,
  alignMaxLabel: "right" as const,
  hideOverlap: true,
  minMargin: 8,
};

export const LEGEND = { textStyle: { color: INK_MUTED }, top: 0 };

type SeriesLike = {
  type?: string;
  color?: unknown;
  itemStyle?: { color?: unknown };
  lineStyle?: { color?: unknown };
};

/** A line series coloured only through lineStyle.color takes that colour as
 * its own. ECharts draws a series' legend icon, tooltip marker and hover dot
 * in the SERIES colour, never in lineStyle.color, and the app registers no
 * palette, so those fell back to ECharts' default blue / green / yellow /
 * red by series order. On the Goal projection the green Optimistic line had
 * a blue dot, the indigo Expected line a green one (seen on a phone,
 * 2026-11-02); every line chart in the app had the same mismatch. The Chart
 * wrapper runs every option through this. An explicit `color` or
 * `itemStyle.color` stays as written; markLine styles and non-line series
 * are left alone. */
export function withSeriesColors<T>(option: T): T {
  if (option == null || typeof option !== "object") return option;
  const series = (option as { series?: unknown }).series;
  if (series == null) return option;
  const fix = (s: unknown): unknown => {
    if (s == null || typeof s !== "object") return s;
    const one = s as SeriesLike;
    const line = one.lineStyle?.color;
    if (one.type !== "line" || typeof line !== "string") return s;
    if (one.color != null || one.itemStyle?.color != null) return s;
    return { ...one, color: line };
  };
  return {
    ...option,
    series: Array.isArray(series) ? series.map(fix) : fix(series),
  };
}
