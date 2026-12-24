import { ACCENT_AREA, CATEGORICAL, DOWN, DOWN_SOFT, FAINT_LINE, GRID, INK, INK_MUTED, LINE, SURFACE, SURFACE_2, UP, UP_SOFT, WARM, X_LABEL } from "../chartTheme";
import { Analysis } from "../api/client";

const AXIS = {
  axisLine: { lineStyle: { color: LINE } },
  axisLabel: { color: INK_MUTED },
  splitLine: { lineStyle: { color: GRID } },
};

type Level = { level: number; touches: number };

/** Which level lines carry their label: two closer than this share of the
 * price axis would print over each other (each keeps its line). */
export function labelled(levels: Level[], span: number, gap = 0.11): Set<number> {
  const out = new Set<number>();
  let last = -Infinity;
  for (const { level } of [...levels].sort((a, b) => a.level - b.level)) {
    if (level - last < span * gap) continue;
    out.add(level);
    last = level;
  }
  return out;
}

const levelText = (v: number) => v.toLocaleString("en-US", { maximumFractionDigits: 2 });

/** Four-pane technical chart: candles+overlays, volume, RSI, MACD. */
export function buildTechnicalChartOption(d: Analysis) {
  const line = (name: string, data: (number | null)[], color: string, width = 1.5, dash = false) => ({
    name,
    type: "line" as const,
    data,
    showSymbol: false,
    xAxisIndex: 0,
    yAxisIndex: 0,
    lineStyle: { width, color, type: dash ? ("dashed" as const) : ("solid" as const) },
    color,
  });
  const lows = d.candles.flatMap((c) => (c ? [Math.min(...(c as number[]))] : []));
  const highs = d.candles.flatMap((c) => (c ? [Math.max(...(c as number[]))] : []));
  const levels = [...(d.support ?? []), ...(d.resistance ?? [])];
  const named = labelled(levels, Math.max(...highs, 0) - Math.min(...lows, Infinity));
  const levelLabel = (kind: "S" | "R", l: Level) =>
    named.has(l.level) ? { formatter: `${kind} ${levelText(l.level)} ×${l.touches}` } : { show: false };
  const paneTitle = (text: string, top: string) => ({
    text, left: 64, top, textStyle: { color: INK_MUTED, fontSize: 11, fontWeight: 500 as const },
  });
  // One shared axis-data array: the four panes are zoom-linked copies.
  return {
    backgroundColor: "transparent",
    animation: false,
    // The three smaller panes had no name on them.
    title: [paneTitle("Volume", "44%"), paneTitle("RSI(14)", "58%"), paneTitle("MACD", "74.6%")],
    tooltip: {
      trigger: "axis",
      axisPointer: { type: "cross" },
      backgroundColor: SURFACE_2,
      borderColor: LINE,
      textStyle: { color: INK, fontSize: 12 },
    },
    axisPointer: { link: [{ xAxisIndex: "all" }] },
    legend: {
      textStyle: { color: INK_MUTED },
      top: 0,
      data: ["Candles", "SMA20", "SMA50", "SMA200", "BB upper", "BB lower"],
    },
    grid: [
      { left: 64, right: 16, top: 32, height: "38%" },
      { left: 64, right: 16, top: "47%", height: "10%" },
      { left: 64, right: 16, top: "61%", height: "12%" },
      { left: 64, right: 16, top: "78%", height: "13%" },
    ],
    xAxis: [0, 1, 2, 3].map((i) => ({
      type: "category" as const,
      gridIndex: i,
      data: d.dates,
      boundaryGap: true,
      axisLine: AXIS.axisLine,
      axisLabel: i === 3 ? X_LABEL : { show: false },
      axisTick: { show: false },
    })),
    yAxis: [
      { gridIndex: 0, scale: true, ...AXIS },
      {
        gridIndex: 1,
        scale: true,
        ...AXIS,
        axisLabel: {
          color: INK_MUTED,
          formatter: (v: number) => (v >= 1e6 ? `${(v / 1e6).toFixed(0)}M` : `${v}`),
        },
        splitNumber: 2,
      },
      { gridIndex: 2, min: 0, max: 100, interval: 35, ...AXIS },
      { gridIndex: 3, scale: true, splitNumber: 2, ...AXIS },
    ],
    dataZoom: [
      { type: "inside", xAxisIndex: [0, 1, 2, 3], start: 0, end: 100 },
      {
        type: "slider",
        xAxisIndex: [0, 1, 2, 3],
        bottom: 4,
        height: 18,
        borderColor: LINE,
        backgroundColor: SURFACE,
        fillerColor: ACCENT_AREA,
        textStyle: { color: INK_MUTED },
      },
    ],
    series: [
      {
        name: "Candles",
        type: "candlestick",
        data: d.candles,
        xAxisIndex: 0,
        yAxisIndex: 0,
        itemStyle: {
          color: UP,
          color0: DOWN,
          borderColor: UP,
          borderColor0: DOWN,
        },
        // Swing-cluster support (below price) / resistance (above) zones.
        markLine: {
          symbol: "none",
          silent: true,
          animation: false,
          // At the start of the line: at its end it lay over the latest prices.
          label: { position: "insideStartTop", fontSize: 10, color: INK_MUTED },
          data: [
            ...(d.support ?? []).map((l) => ({
              yAxis: l.level,
              lineStyle: { color: UP, type: "dashed" as const, opacity: 0.55 },
              label: levelLabel("S", l),
            })),
            ...(d.resistance ?? []).map((l) => ({
              yAxis: l.level,
              lineStyle: { color: DOWN, type: "dashed" as const, opacity: 0.55 },
              label: levelLabel("R", l),
            })),
          ],
        },
      },
      line("SMA20", d.sma20, CATEGORICAL[0]),
      line("SMA50", d.sma50, WARM),
      line("SMA200", d.sma200, CATEGORICAL[6]),
      line("BB upper", d.bb_upper, FAINT_LINE, 1, true),
      line("BB lower", d.bb_lower, FAINT_LINE, 1, true),
      {
        name: "Volume",
        type: "bar",
        data: d.volume.map((v, i) => ({
          value: v,
          itemStyle: {
            color:
              d.candles[i] && d.candles[i][1] >= d.candles[i][0]
                ? UP_SOFT
                : DOWN_SOFT,
          },
        })),
        xAxisIndex: 1,
        yAxisIndex: 1,
      },
      {
        name: "RSI(14)",
        type: "line",
        data: d.rsi14,
        showSymbol: false,
        xAxisIndex: 2,
        yAxisIndex: 2,
        lineStyle: { width: 1.5, color: CATEGORICAL[2] },
        color: CATEGORICAL[2],
        markLine: {
          symbol: "none",
          // Inside the plot: at the line's end it was cut by the chart's edge.
          label: { position: "insideEndTop", fontSize: 10, color: INK_MUTED },
          lineStyle: { color: FAINT_LINE, type: "dashed" },
          data: [{ yAxis: 30 }, { yAxis: 70 }],
        },
      },
      {
        name: "MACD",
        type: "line",
        data: d.macd,
        showSymbol: false,
        xAxisIndex: 3,
        yAxisIndex: 3,
        lineStyle: { width: 1.5, color: CATEGORICAL[0] },
        color: CATEGORICAL[0],
      },
      {
        name: "Signal",
        type: "line",
        data: d.macd_signal,
        showSymbol: false,
        xAxisIndex: 3,
        yAxisIndex: 3,
        lineStyle: { width: 1.5, color: WARM },
        color: WARM,
      },
      {
        name: "Histogram",
        type: "bar",
        data: d.macd_hist.map((v) => ({
          value: v,
          itemStyle: {
            color: v != null && v >= 0 ? UP_SOFT : DOWN_SOFT,
          },
        })),
        xAxisIndex: 3,
        yAxisIndex: 3,
      },
    ],
  };
}
