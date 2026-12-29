import { useState } from "react";

import { DividendSuggestions, IncomeReport } from "../api/client";
import { AXIS, LEGEND, SPLIT_LINE, SURFACE, TOOLTIP, X_LABEL } from "../chartTheme";
import { fmtCompact, fmtMoney, fmtNum, fmtPct, fmtPct1 } from "../format";
import { foldRows, incomeChartData, incomeNote, yearOnYear } from "../income";
import Chart from "./Chart";
import { DismissedDividends } from "./DividendsPanel";
import { ErrorNote, Hint, Spinner, StatCard } from "./ui";
import PhoneFold from "./PhoneFold";

/** The ECharts option for the stacked income bars (pure, for the tests). */
export function incomeChartOption(report: IncomeReport, mode: "months" | "years") {
  const data = incomeChartData(report, mode);
  const base = report.base_currency;
  return {
    backgroundColor: "transparent",
    tooltip: {
      ...TOOLTIP,
      trigger: "axis",
      // At once: a band still gliding sits on another month than the label names.
      axisPointer: { type: "shadow", animation: false },
      formatter: (ps: unknown) => {
        const arr = (Array.isArray(ps) ? ps : [ps]) as {
          dataIndex: number;
          marker: string;
          seriesName: string;
          value: number;
          axisValue: string;
        }[];
        if (!arr.length) return "";
        const i = arr[0].dataIndex;
        const lines = arr
          .filter((p) => p.value > 0)
          .sort((a, b) => b.value - a.value)
          .map((p) => `${p.marker} ${p.seriesName}: ${fmtMoney(p.value, base)}`);
        return [`<strong>${arr[0].axisValue}</strong> · ${fmtMoney(data.totals[i], base)}`, ...lines].join("<br/>");
      },
    },
    legend: { ...LEGEND, type: "scroll" },
    grid: { left: 52, right: 12, top: 34, bottom: 26 },
    xAxis: {
      type: "category",
      data: data.categories,
      ...AXIS,
      axisTick: { show: false },
      axisLabel: X_LABEL,
    },
    yAxis: {
      type: "value",
      splitLine: SPLIT_LINE,
      axisLabel: { color: AXIS.axisLabel.color, formatter: (v: number) => fmtCompact(v, base) },
    },
    series: data.series.map((s) => ({
      name: s.name,
      type: "bar",
      stack: "income",
      data: s.data,
      barMaxWidth: 26,
      // A 2 px surface gap between stacked segments (1 px of border each).
      itemStyle: { color: s.color, borderColor: SURFACE, borderWidth: 1 },
      emphasis: { focus: "series" },
    })),
  };
}

/** Stage 9 (E1): recorded dividends by month and year, the last 12 months,
 * an estimate of the next 12 and the yield on cost per holding, all in the
 * base currency at each payment date's rate. */
export default function IncomePanel({
  report,
  loading,
  error,
  suggestions,
  onChanged,
  jump = false,
}: {
  report: IncomeReport | null;
  loading: boolean;
  error: string | null;
  /** Shown here only when the Dividends to confirm panel is not on the page. */
  suggestions: DividendSuggestions | null;
  onChanged: () => void;
  /** A link led here (the Dashboard's Dividends): open, at the top. */
  jump?: boolean;
}) {
  const [mode, setMode] = useState<"months" | "years">("months");
  const [allRows, setAllRows] = useState(false);
  const confirmPanelShown =
    !!suggestions && (suggestions.suggestions.length > 0 || suggestions.waiting.length > 0);

  const body = () => {
    if (loading && !report) return <Spinner label="Adding up dividends…" />;
    if (!report) return error ? <ErrorNote message={error} /> : null;
    const empty = report.recorded_count === 0 && report.holdings.length === 0;
    if (empty) {
      return (
        <div className="muted" style={{ fontSize: 13, marginTop: 8 }}>
          No dividends recorded yet. They show up here by month and year as you record them, or
          confirm the ones the app suggests.
          {report.unconverted.length > 0 && <UnconvertedNote report={report} />}
        </div>
      );
    }
    const yoy = yearOnYear(report);
    const chartEmpty =
      mode === "months" ? report.months.every((m) => m.total === 0) : report.years.length === 0;
    const { shown, hidden } = foldRows(report.holdings, allRows, 8);
    const base = report.base_currency;
    return (
      <>
        <div className="grid stat-cards income-cards" style={{ marginTop: 10 }}>
          <StatCard
            label="Last 12 months"
            value={fmtMoney(report.last_12m, base)}
            sub={
              report.prior_12m > 0
                ? `${fmtPct(yoy)} vs the 12 months before (${fmtMoney(report.prior_12m, base)})`
                : `${report.recorded_count} dividend${report.recorded_count === 1 ? "" : "s"} recorded in all`
            }
          />
          <StatCard
            label="Next 12 months (estimate)"
            value={report.forward_12m != null ? `≈ ${fmtMoney(report.forward_12m, base)}` : "—"}
            sub={
              report.forward_incomplete
                ? "today's shares × the last 12 months' dividends; some holdings left out"
                : "today's shares × the last 12 months' dividends per share"
            }
            title="An estimate, not a forecast: it assumes every holding pays what it paid over the last 12 months, per share"
          />
        </div>

        <div className="row-split" style={{ marginTop: 14 }}>
          <span className="muted" style={{ fontSize: 12 }}>
            {mode === "months" ? "By month, the last 24" : "By year"} · {base}
          </span>
          <div className="theme-pills income-mode" role="group" aria-label="Show income by">
            {(["months", "years"] as const).map((m) => (
              <button
                key={m}
                type="button"
                className={"ghost" + (mode === m ? " active" : "")}
                aria-pressed={mode === m}
                onClick={() => setMode(m)}
              >
                {m === "months" ? "Months" : "Years"}
              </button>
            ))}
          </div>
        </div>
        {chartEmpty ? (
          <div className="muted" style={{ fontSize: 13, padding: "16px 0" }}>
            Nothing recorded in the last 24 months.
          </div>
        ) : (
          <Chart option={incomeChartOption(report, mode)} style={{ height: 250 }} notMerge />
        )}

        {report.holdings.length > 0 && (
          <div className="table-wrap" style={{ marginTop: 10 }}>
            <table className="tight income-table">
              <thead>
                <tr>
                  <th>Holding</th>
                  <th className="num hide-sm" title="Dividends per share over the last 12 months">Per share, 12 mo</th>
                  <th className="num" title="Today's shares × the last 12 months' dividends per share">Next 12 mo</th>
                  <th className="num" title="The last 12 months' dividends per share ÷ your average cost per share">Yield on cost</th>
                  <th className="num hide-sm" title="Recorded over the last 12 months, in the base currency">Received, 12 mo</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((h) => (
                  <tr key={h.ticker}>
                    <td className="ticker-cell">
                      {h.ticker}
                      {h.note && <div className="muted small income-note">{incomeNote(h.note)}</div>}
                    </td>
                    <td className="num hide-sm">
                      {h.dps_12m != null ? `${fmtNum(h.dps_12m, 4)} ${h.currency}` : "—"}
                    </td>
                    <td className="num">
                      {h.forward_base != null ? (
                        <>≈ {fmtMoney(h.forward_base, base)}</>
                      ) : h.forward != null ? (
                        <>≈ {fmtMoney(h.forward, h.currency)}</>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="num">{h.yield_on_cost_pct != null ? fmtPct1(h.yield_on_cost_pct) : "—"}</td>
                    <td className="num hide-sm">{fmtMoney(h.received_12m, base)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {hidden > 0 && (
              <div className="tx-more">
                <button type="button" className="ghost" onClick={() => setAllRows(true)}>
                  Show {hidden} more
                </button>
              </div>
            )}
          </div>
        )}
        {report.unconverted.length > 0 && <UnconvertedNote report={report} />}
      </>
    );
  };

  return (
    <PhoneFold keep="portfolio.income" title="Income" note={report?.forward_12m != null ? `≈ ${fmtMoney(report.forward_12m, report.base_currency)} a year` : undefined} className="income-panel" jump={jump}>
      <Hint>
        Your recorded dividends (the DIVIDEND transactions) in {report?.base_currency ?? "the base currency"},
        each converted at the stored exchange rate of its own date. The chart shows the last 24 months
        or every year, by holding. The next 12 months are an estimate: today&apos;s shares × what each
        holding paid per share over the last 12 months (Yahoo&apos;s history), not a forecast. Yield on cost
        is that per-share amount ÷ your average cost per share.
      </Hint>
      {error && report && <ErrorNote message={error} />}
      {body()}
      {!confirmPanelShown && <DismissedDividends data={suggestions} onChanged={onChanged} />}
    </PhoneFold>
  );
}

function UnconvertedNote({ report }: { report: IncomeReport }) {
  return (
    <div className="muted small" style={{ marginTop: 8 }}>
      No stored {report.unconverted.join(", ")} → {report.base_currency} rate yet: those amounts are left
      out until the next price refresh stores one.
    </div>
  );
}
