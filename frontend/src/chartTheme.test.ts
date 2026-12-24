import { describe, expect, it } from "vitest";

import { ACCENT, DOWN, INK_MUTED, UP, WARM, phoneOption, withSeriesColors } from "./chartTheme";

describe("withSeriesColors", () => {
  it("gives each line series its line's colour (the Goal projection, 2026-11-02)", () => {
    const option = {
      legend: {},
      series: [
        { name: "Optimistic", type: "line", data: [1], lineStyle: { type: "dashed", color: UP } },
        {
          name: "Expected",
          type: "line",
          data: [1],
          lineStyle: { width: 2, color: ACCENT },
          markLine: { lineStyle: { color: WARM, type: "dashed" } },
        },
        { name: "Conservative", type: "line", data: [1], lineStyle: { color: DOWN } },
        { name: "Your pace", type: "line", data: [1], lineStyle: { type: "dotted", color: INK_MUTED } },
      ],
    };
    const out = withSeriesColors(option);
    expect(out.series.map((s) => (s as { color?: string }).color)).toEqual([UP, ACCENT, DOWN, INK_MUTED]);
    // The target markLine keeps its own colour, and the input is not mutated.
    expect((out.series[1] as { markLine?: unknown }).markLine).toEqual({ lineStyle: { color: WARM, type: "dashed" } });
    expect((option.series[0] as { color?: string }).color).toBeUndefined();
    expect(out.legend).toBe(option.legend);
  });

  it("keeps an explicit series colour or itemStyle colour", () => {
    const out = withSeriesColors({
      series: [
        { type: "line", color: "#111111", lineStyle: { color: UP } },
        { type: "line", itemStyle: { color: "#222222" }, lineStyle: { color: UP } },
      ],
    });
    expect((out.series[0] as { color?: string }).color).toBe("#111111");
    expect((out.series[1] as { color?: string }).color).toBeUndefined();
  });

  it("leaves non-line series, gradient line colours and series-less options alone", () => {
    const bar = { type: "bar", data: [1] };
    const gradient = { type: "line", lineStyle: { color: { type: "linear", colorStops: [] } } };
    const out = withSeriesColors({ series: [bar, gradient] });
    expect(out.series[0]).toBe(bar);
    expect(out.series[1]).toBe(gradient);
    const plain = { title: { text: "x" } };
    expect(withSeriesColors(plain)).toBe(plain);
    expect(withSeriesColors(undefined)).toBeUndefined();
  });

  it("handles a single series object", () => {
    const out = withSeriesColors({ series: { type: "line", lineStyle: { color: DOWN } } });
    expect((out.series as { color?: string }).color).toBe(DOWN);
  });
});

describe("phoneOption", () => {
  const legend = { top: 0, textStyle: { color: "x" } };
  const chart = (top: number, names: number) => ({ legend, grid: { left: 60, top }, series: Array(names).fill({}) });

  it("puts a short legend on one scrolling line and takes back a second line's room", () => {
    const out = phoneOption(chart(62, 3)) as { legend: object; grid: object };
    expect(out.legend).toMatchObject({ type: "scroll", top: 0, itemWidth: 14, textStyle: { color: "x", fontSize: 11 } });
    expect(out.grid).toEqual({ left: 60, top: 36 });
    expect(phoneOption(chart(36, 3)).grid).toEqual({ left: 60, top: 36 });
  });

  it("lets four or more names wrap where the chart keeps the room", () => {
    const out = phoneOption(chart(62, 5)) as { legend: { type?: string }; grid: object };
    expect(out.legend.type).toBeUndefined();
    expect(out.grid).toEqual({ left: 60, top: 62 });
  });

  it("leaves a drag to the page and keeps the slider", () => {
    const zoomable = { dataZoom: [{ type: "inside", start: 0 }, { type: "slider" }] };
    expect(phoneOption(zoomable).dataZoom).toEqual([
      { type: "inside", start: 0, moveOnMouseMove: false, preventDefaultMouseMove: false },
      { type: "slider" },
    ]);
  });

  it("moves only the first pane of a chart with several, and leaves a chart without a legend", () => {
    const panes = { legend, grid: [{ top: 32 }, { top: "47%" }], series: [] };
    expect(phoneOption(panes).grid).toEqual([{ top: 46 }, { top: "47%" }]);
    const bare = { grid: { top: 10 } };
    expect(phoneOption(bare)).toBe(bare);
  });
});
