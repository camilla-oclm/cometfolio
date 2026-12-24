import { newsPath } from "../globalSearch";
import { ACCENT, ACCENT_AREA, INK, LINE, SURFACE_2 } from "../chartTheme";
import Chart from "./Chart";
import { Link } from "react-router";
import { api, SentimentTrailPoint } from "../api/client";
import { useFetch } from "../hooks/useFetch";
import { parseServerDate } from "../format";
import { ErrorNote, Spinner, ToneBadge } from "./ui";

function fmtScore(v: number | null | undefined): string {
  return v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2);
}

function daysAgo(iso: string | null): string {
  if (!iso) return "—";
  const days = Math.floor((Date.now() - parseServerDate(iso).getTime()) / 86_400_000);
  return days <= 0 ? "today" : days === 1 ? "1d ago" : `${days}d ago`;
}

function trailOption(trail: SentimentTrailPoint[]) {
  return {
    backgroundColor: "transparent",
    grid: { left: 6, right: 6, top: 6, bottom: 6 },
    tooltip: {
      trigger: "axis",
      backgroundColor: SURFACE_2,
      borderColor: LINE,
      textStyle: { color: INK },
      valueFormatter: (v: number | null) => (v == null ? "—" : v.toFixed(2)),
    },
    xAxis: { type: "category", data: trail.map((p) => p.date), show: false },
    yAxis: { type: "value", min: -1, max: 1, show: false },
    series: [
      {
        name: "avg score",
        type: "line",
        data: trail.map((p) => p.avg_score),
        showSymbol: false,
        lineStyle: { width: 2, color: ACCENT },
        areaStyle: { color: ACCENT_AREA },
        markLine: {
          silent: true,
          symbol: "none",
          label: { show: false },
          lineStyle: { color: LINE },
          data: [{ yAxis: 0 }],
        },
      },
    ],
  };
}

/** Per-ticker news-sentiment rollup + snapshot trail (Research page). */
export default function SentimentPanel({ ticker }: { ticker: string }) {
  const detail = useFetch(() => api.tickerSentiment(ticker), [ticker]);

  if (detail.loading)
    return (
      <div className="panel mt">
        <Spinner />
      </div>
    );
  if (detail.error)
    return (
      <div className="panel mt">
        <ErrorNote message={detail.error} />
      </div>
    );
  const d = detail.data!;

  return (
    <div className="panel mt">
      <div className="row-split">
        <h3>News sentiment</h3>
        {d.rollup && (
          <ToneBadge tone={d.rollup.label}>
            {d.flipped ? "⚡ " : ""}
            {d.rollup.label} {fmtScore(d.rollup.avg_score)}
          </ToneBadge>
        )}
      </div>
      {d.rollup ? (
        <>
          <div className="muted" style={{ fontSize: 12 }}>
            {d.rollup.analyzed} article{d.rollup.analyzed === 1 ? "" : "s"} analyzed —{" "}
            {d.rollup.bullish}↑ {d.rollup.neutral}→ {d.rollup.bearish}↓
            {d.flipped && d.prev_label ? ` · ⚡ flipped from ${d.prev_label}` : ""} · last
            news {daysAgo(d.latest_news_at)} ({d.articles_7d} this week)
          </div>
          {d.trail.length >= 2 && (
            <Chart option={trailOption(d.trail)} style={{ height: 90 }} />
          )}
          <Link to={newsPath(ticker)} style={{ fontSize: 12 }}>
            Open articles & briefs →
          </Link>
        </>
      ) : (
        <div className="muted">
          No analyzed news for {ticker} yet — fetch & analyze on the{" "}
          <Link to={newsPath(ticker)}>News page</Link>, or run a sweep.
        </div>
      )}
    </div>
  );
}
