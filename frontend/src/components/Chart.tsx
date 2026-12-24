import * as echarts from "echarts/core";
import { BarChart, CandlestickChart, LineChart, PieChart } from "echarts/charts";
import {
  AxisPointerComponent,
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TitleComponent,
  TooltipComponent,
} from "echarts/components";
import { LabelLayout } from "echarts/features";
import { CanvasRenderer } from "echarts/renderers";
import ReactEChartsCore from "echarts-for-react/esm/core";
import type { EChartsReactProps } from "echarts-for-react";

import { useSyncExternalStore } from "react";

import { phoneOption, resolveChartColors, withSeriesColors } from "../chartTheme";
import { V5_THEME, V5_THEME_NAME } from "../chartV5Theme";
import usePhone from "../hooks/usePhone";
import { subscribeTheme, themeVersion } from "../theme";

// Only what the app actually renders is registered — this is what lets the
// echarts vendor chunk tree-shake down from the full ~1MB build. Register a
// new chart/component type HERE before using it in an option object, or the
// chart silently renders empty.
echarts.use([
  BarChart,
  CandlestickChart,
  LineChart,
  PieChart,
  AxisPointerComponent,
  DataZoomComponent,
  GridComponent,
  LegendComponent,
  MarkLineComponent,
  TitleComponent,
  TooltipComponent,
  LabelLayout,
  CanvasRenderer,
]);

// ECharts 6 changed its default look; every chart starts from the ECharts 5
// theme so unset options keep drawing as before (see chartV5Theme.ts).
echarts.registerTheme(V5_THEME_NAME, V5_THEME);

/** App-wide ECharts wrapper around the tree-shaken echarts/core build. Every
 * option goes through withSeriesColors, so a line's legend icon, tooltip
 * marker and hover dot wear the line's own colour, and then through
 * resolveChartColors, which swaps the theme's var(--token) colours for the
 * computed ones (a canvas cannot read CSS variables). The wrapper follows the
 * theme version: on a change of the switch or of the system setting it
 * resolves the colours again and redraws the chart (a new key), no reload. */
export default function Chart(props: Omit<EChartsReactProps, "echarts">) {
  const version = useSyncExternalStore(subscribeTheme, themeVersion, themeVersion);
  const phone = usePhone();
  const option = resolveChartColors(withSeriesColors(phone ? phoneOption(props.option) : props.option));
  // Over a zoomable chart the browser keeps only the vertical scroll: a pinch
  // is the chart's, not the page's.
  const style = phone && props.option.dataZoom ? { ...props.style, touchAction: "pan-y" } : props.style;
  return (
    <ReactEChartsCore key={version} echarts={echarts} theme={V5_THEME_NAME} {...props} style={style} option={option} />
  );
}
