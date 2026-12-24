import { useState } from "react";
import { Link } from "react-router";
import Chart from "../components/Chart";
import { api, CashReport, HistoryPoint, PerformancePoint, RiskReport, ThemeExposure } from "../api/client";
import { headlineTheme } from "../components/Themes";
import { useFetch } from "../hooks/useFetch";
import {
  currencySymbol,
  fmtMoney,
  fmtPct,
  fmtPct1,
  fmtTime,
  isWeekendLocal,
  toneColor,
} from "../format";
import OneButtonPanel from "../components/OneButtonPanel";
import { TodayPanel } from "../components/CallRegistry";
import DailyBriefCard from "../components/DailyBriefCard";
import { ShareModal } from "../components/ShareCard";
import { windowHistory, windowPerformance, windowShadow } from "../chartWindow";
import ContributionPanel from "../components/ContributionPanel";
import PeriodPills from "../components/PeriodPills";
import { allocationRows } from "../allocation";
import { AsOf, EmptyState, ErrorNote, Hint, Spinner, StatCard } from "../components/ui";
import {
  ACCENT,
  ACCENT_AREA,
  AXIS,
  GRID,
  INK_MUTED,
  LEGEND,
  REF_GREEN,
  TOOLTIP,
  WARM,
  X_LABEL,
} from "../chartTheme";

// Curated benchmark choices; the API accepts any Yahoo symbol.
const BENCHMARKS: Record<string, string> = {
  SPY: "S&P 500",
  URTH: "MSCI World",
  QQQ: "Nasdaq-100",
  ACWI: "MSCI ACWI",
};

export default function Dashboard() {
  const summary = useFetch(() => api.summary(), []);
  const history = useFetch(() => api.history(), []);
  const performance = useFetch(() => api.performance(), []);
  const status = useFetch(() => api.dataStatus(), []);
  const cash = useFetch(() => api.cash(), []);
  const settings = useFetch(() => api.settings(), []);
  const mood = useFetch(() => api.mood(), []);
  const brief = useFetch(() => api.dailyBrief(), []);
  const risk = useFetch(() => api.risk(), []);
  // The shadow book (WP6): the portfolio that followed every call, drawn
  // beside the real one on the performance chart.
  const shadow = useFetch(() => api.shadowBook(), []);
  const [periodDays, setPeriodDays] = useState<number | null>(null);
  const [sharing, setSharing] = useState(false);
  // A One Button run may have extracted new calls — bump to refetch the
  // Today table with everything else.
  const [todayVersion, setTodayVersion] = useState(0);

  const benchmark = settings.data?.benchmark ?? "SPY";
  const benchLabel = BENCHMARKS[benchmark] ?? benchmark;
  const [benchError, setBenchError] = useState<string | null>(null);
  const changeBenchmark = async (b: string) => {
    try {
      await api.updateSettings({ benchmark: b });
      setBenchError(null);
      settings.reload();
      performance.reload();
    } catch (err) {
      // Without this, a failed save is silent and the select just snaps back.
      setBenchError((err as Error).message);
    }
  };

  const reloadAll = () => {
    summary.reload();
    history.reload();
    performance.reload();
    shadow.reload();
    status.reload();
    cash.reload();
    mood.reload();
    brief.reload(); // a One Button run may have just written today's brief
    risk.reload(); // cluster weight moves with quotes
    setTodayVersion((v) => v + 1);
  };

  // The ↻ button: force a LIVE quote pull server-side (reads otherwise serve
  // from the cache, re-warmed every ~15 min in the background), then re-read
  // everything. On failure the reload still repaints from cached values.
  const [refreshing, setRefreshing] = useState(false);
  const refreshLive = async () => {
    setRefreshing(true);
    try {
      await api.refreshQuotes();
    } catch {
      // Yahoo unreachable — cached data is all there is; reload it anyway.
    } finally {
      setRefreshing(false);
    }
    reloadAll();
  };

  // A spinner only while there is nothing to show (2026-12-22 review).
  if (!summary.data) {
    return summary.error ? <ErrorNote message={summary.error} /> : <Spinner label="Loading portfolio…" />;
  }

  const s = summary.data;
  // Deposits-only portfolios (cash recorded, nothing bought yet) still have
  // real money — show the normal dashboard, not the empty state.
  const hasCash = s.cash_total != null && s.cash_total !== 0;
  if (s.holdings_count === 0 && s.realized_pnl === 0 && s.dividends === 0 && !hasCash) {
    return (
      <>
        <h1 className="page-title">Dashboard</h1>
        <div className="panel">
          <EmptyState icon="📈" title="No holdings yet">
            Add your first buy on the <Link to="/portfolio">Portfolio</Link> page and
            your dashboard will come to life.
          </EmptyState>
        </div>
      </>
    );
  }

  const lastQuote = status.data?.last_quote_fetch
    ? fmtTime(new Date(status.data.last_quote_fetch))
    : "—";

  // One trailing window drives both time charts (TWR rebases to 100 at the
  // window start; the value chart just slices).
  const shadowWindow =
    shadow.data && shadow.data.points.length > 0 ? windowShadow(shadow.data.points, periodDays) : null;
  const perfWindow = performance.data
    ? windowPerformance(performance.data, periodDays)
    : null;
  const histWindow = history.data ? windowHistory(history.data, periodDays) : null;

  const totalWithCash = s.cash_total != null ? s.total_value + s.cash_total : null;
  const totalPnl = s.unrealized_pnl + s.realized_pnl;

  return (
    <div className="dash">
      <div className="row-split dash-head">
        <div>
          <h1 className="page-title">Dashboard</h1>
          <p className="page-sub">
            Your portfolio at a glance, in {s.base_currency}.
            <AsOf at={summary.updatedAt} />
          </p>
        </div>
        <div className="page-actions">
          <button
            className="ghost"
            onClick={() => void refreshLive()}
            disabled={refreshing}
            title="Pull live quotes now (they otherwise refresh in the background every ~15 min)"
          >
            {refreshing ? "Refreshing…" : "↻ Refresh"}
          </button>
          <div className="muted fetch-note">
            Last fetch {lastQuote} · auto ~15 min
          </div>
        </div>
      </div>

      {summary.error && <ErrorNote message={summary.error} />}

      {/* What to do today comes before how the day went: the standing
          calls, most urgent first (2026-09-06 review, U1) — as a recap of
          chips since 2026-09-09; the full table with its tickets and
          buttons lives on the Advisor page. */}
      <TodayPanel compact hideWhenEmpty linkToAdvisor version={todayVersion} />

      <OneButtonPanel onComplete={reloadAll} />

      <DailyBriefCard data={brief.data} error={brief.error} onReload={brief.reload} />

      {s.unpriced_count > 0 && (
        <div className="warn-note" style={{ marginBottom: 16 }}>
          ⚠ No live price for {s.unpriced_tickers.join(", ")} — excluded from value
          and P&L totals. Check the ticker symbol(s) or try again in a minute.
        </div>
      )}
      {s.unconverted_tickers.length > 0 && (
        <div className="warn-note" style={{ marginBottom: 16 }}>
          ⚠ No exchange rate for {s.unconverted_tickers.join(", ")}: realized gains and dividends left out.
        </div>
      )}

      <div className="grid stat-cards">
        <StatCard
          label="Total value"
          value={fmtMoney(totalWithCash ?? s.total_value)}
          sub={
            totalWithCash != null
              ? `holdings ${fmtMoney(s.total_value)} + cash ${fmtMoney(s.cash_total)}`
              : `${s.holdings_count} holding${s.holdings_count === 1 ? "" : "s"}`
          }
        />
        {/* On a weekend the figure is Friday's move — "Today" would read as
            a live market that isn't there. */}
        <StatCard
          label={isWeekendLocal() ? "Last session" : "Today"}
          value={fmtMoney(s.day_change)}
          sub={fmtPct(s.day_change_pct)}
          subColor={toneColor(s.day_change_pct)}
        />
        <StatCard
          label="Total P&L"
          value={fmtMoney(totalPnl)}
          sub={`unrealized ${fmtMoney(s.unrealized_pnl)} · realized ${fmtMoney(
            s.realized_pnl
          )}`}
          subColor={toneColor(totalPnl)}
        />
        <StatCard
          label="Return (XIRR)"
          value={s.xirr_pct != null ? fmtPct(s.xirr_pct) : "—"}
          sub={
            (s.xirr_annualized ? "money-weighted p.a." : "money-weighted") +
            (s.xirr_since ? ` · since ${s.xirr_since}` : "")
          }
          subColor={toneColor(s.xirr_pct)}
        />
      </div>

      {/* The secondary tiles (2026-09-09 review F11): a second row on
          desktop, a row of small chips on a phone — each a link where it
          has a page of its own. */}
      <div className="grid stat-cards secondary">
        <StatCard
          label="Unrealized P&L"
          value={fmtMoney(s.unrealized_pnl)}
          sub={
            Math.abs(s.unrealized_fx_pnl) >= 0.005
              ? `${fmtPct(s.unrealized_pnl_pct)} · price ${fmtMoney(
                  s.unrealized_price_pnl
                )} · FX ${fmtMoney(s.unrealized_fx_pnl)}`
              : fmtPct(s.unrealized_pnl_pct)
          }
          subColor={toneColor(s.unrealized_pnl)}
        />
        <StatCard label="Dividends" value={fmtMoney(s.dividends)} />
        {risk.data && risk.data.themes.length > 0 && <ThemeTile themes={risk.data.themes} />}
        {mood.data && mood.data.bullish + mood.data.neutral + mood.data.bearish > 0 && (
          <Link to="/news" style={{ textDecoration: "none", color: "inherit" }}>
            <StatCard
              label="News mood"
              value={
                mood.data.label
                  ? mood.data.label[0].toUpperCase() + mood.data.label.slice(1)
                  : "—"
              }
              sub={
                `${mood.data.bullish}↑ ${mood.data.neutral}→ ${mood.data.bearish}↓` +
                (mood.data.market?.label
                  ? ` · market ${mood.data.market.flipped ? "⚡" : ""}${mood.data.market.label}`
                  : "")
              }
              subColor={toneColor(mood.data.avg_score)}
            />
          </Link>
        )}
      </div>

      <div className="panel mt">
        <div className="row-split">
          <h3>Performance vs {benchLabel} — deposits excluded</h3>
          <div className="perf-controls" style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <PeriodPills value={periodDays} onChange={setPeriodDays} />
            <button
              type="button"
              className="quiet-sm"
              onClick={() => setSharing(true)}
              title="Render a shareable PNG of your performance — % only by default"
            >
              📤 Share
            </button>
            <select
              value={benchmark}
              aria-label="Benchmark"
              onChange={(e) => void changeBenchmark(e.target.value)}
              title="Benchmark"
            >
              {Object.entries(BENCHMARKS).map(([v, label]) => (
                <option key={v} value={v}>
                  {label}
                </option>
              ))}
              {!BENCHMARKS[benchmark] && (
                <option value={benchmark}>{benchmark}</option>
              )}
            </select>
          </div>
        </div>
        {benchError && <ErrorNote message={`Benchmark change failed: ${benchError}`} />}
        {shadow.data && shadow.data.calls > 0 && (
          <div
            className="muted"
            style={{ fontSize: 12, marginBottom: 4 }}
            title="The shadow book: your trade log plus one synthetic trade per call you did not act on, applied on the call day at the call's basis price and stated size — what following every call would have been worth, flows stripped like the other lines"
          >
            Dashed line · {shadow.data.summary}
          </div>
        )}
        <Hint label="how to read it" className="mb">
          Time-weighted return: adding or withdrawing cash doesn't move these lines, only
          price action and dividends do. The dashed line is the book that followed every
          advisor call at its stated size on the call day — "with advice vs without" on one
          axis.
        </Hint>
        <ChartOrState
          fetch={performance}
          empty="Performance appears once price history is available."
          option={
            perfWindow && perfWindow.length > 0
              ? performanceChartOption(perfWindow, benchLabel, shadowWindow)
              : null
          }
          height={300}
        />
        {sharing && <ShareModal onClose={() => setSharing(false)} />}
      </div>

      <ContributionPanel periodDays={periodDays} onPeriod={setPeriodDays} version={todayVersion} benchmark={benchmark} />

      <div className="panel mt">
        <div className="row-split" style={{ marginBottom: 10 }}>
          <h3 style={{ margin: 0 }}>Portfolio value & invested capital</h3>
          <PeriodPills value={periodDays} onChange={setPeriodDays} />
        </div>
        <ChartOrState
          fetch={history}
          empty="History appears once price data can be fetched for your holdings."
          option={
            histWindow && histWindow.length > 0 ? historyChartOption(histWindow) : null
          }
          height={300}
        />
      </div>

      {risk.data && <AllocationPanel risk={risk.data} />}

      <div className="panel mt">
        {cash.error && <ErrorNote message={cash.error} />}
        {cash.data ? <CashPanel report={cash.data} /> : !cash.error && <Spinner />}
      </div>
    </div>
  );
}

/** A small Allocation panel (2026-11-14 review F10): by theme, or by sector
 * when there are no themes. Fed by the Risk report the page already loads;
 * the full breakdown stays on the Risk page. */
function AllocationPanel({ risk }: { risk: RiskReport }) {
  const { by, rows } = allocationRows(risk);
  if (rows.length === 0) return null;
  return (
    <div className="panel mt allocation-panel">
      <div className="row-split">
        <h3>Allocation by {by}</h3>
        <Link to="/risk" className="muted" style={{ fontSize: 12 }}>
          Risk details ›
        </Link>
      </div>
      <div
        className="alloc-strip"
        role="img"
        aria-label={rows.map((r) => `${r.label} ${fmtPct1(r.pct)}`).join(", ")}
      >
        {rows.map((r) => (
          <span key={r.label} style={{ width: `${Math.max(r.pct, 0)}%`, background: r.color }} />
        ))}
      </div>
      <ul className="alloc-legend">
        {rows.map((r) => (
          <li key={r.label}>
            <span className="alloc-dot" style={{ background: r.color }} />
            <span className="alloc-name">{r.label}</span>
            <span className="alloc-pct">{fmtPct1(r.pct)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The themes tile (2026-11-01; was the one "Risk cluster" tile): the
 * theme nearest its cap — or furthest over it — and how many others are
 * above theirs; with no cap anywhere, the largest theme. Opens /risk. */
function ThemeTile({ themes }: { themes: ThemeExposure[] }) {
  const t = headlineTheme(themes);
  if (!t) return null;
  const over = t.cap_pct != null && t.pct > t.cap_pct;
  const othersOver = themes.filter(
    (x) => x.id !== t.id && x.cap_pct != null && x.pct > x.cap_pct
  ).length;
  const sub =
    t.name +
    (t.cap_pct != null ? ` · ${over ? "above" : "within"} ${fmtPct1(t.cap_pct)} cap` : "") +
    (othersOver ? ` · ${othersOver} more above cap` : "");
  return (
    <Link to="/risk" style={{ textDecoration: "none", color: "inherit" }}>
      <StatCard
        label="Risk theme"
        value={fmtPct1(t.pct)}
        sub={sub}
        title={sub}
        subColor={over || othersOver ? "var(--red)" : undefined}
        // Phones show the tile as a chip without its sub line: the number
        // itself says "above cap".
        valueColor={over ? "var(--red)" : undefined}
      />
    </Link>
  );
}

function CashPanel({ report }: { report: CashReport }) {
  if (!report.has_flows) {
    return (
      <>
        <h3>Cash positions</h3>
        <EmptyState icon="💶" title="No deposits recorded yet">
          Import your broker statement on the <Link to="/portfolio">Portfolio</Link>{" "}
          page (or add deposits on the <Link to="/goal">Goal</Link> page) and your
          uninvested cash per currency appears here.
        </EmptyState>
      </>
    );
  }

  const anyNegative = report.positions.some((p) => p.balance < 0);

  const breakdown = (p: (typeof report.positions)[number]) => {
    const parts: string[] = [];
    if (p.flows_in) parts.push(`in ${fmtMoney(p.flows_in, p.currency)}`);
    if (p.flows_out) parts.push(`out ${fmtMoney(p.flows_out, p.currency)}`);
    if (p.invested) parts.push(`invested ${fmtMoney(p.invested, p.currency)}`);
    if (p.proceeds) parts.push(`sold ${fmtMoney(p.proceeds, p.currency)}`);
    if (p.dividends) parts.push(`dividends ${fmtMoney(p.dividends, p.currency)}`);
    return parts.join(" · ");
  };

  return (
    <>
      <div className="row-split">
        <h3>Cash positions</h3>
        {report.total_base != null && (
          <span className="muted">
            Total ≈ <strong style={{ color: "var(--text)" }}>{fmtMoney(report.total_base)}</strong>
            {report.total_free_base != null &&
              report.total_free_base !== report.total_base && (
                <>
                  {" · free "}
                  <strong style={{ color: "var(--text)" }}>
                    {fmtMoney(report.total_free_base)}
                  </strong>
                </>
              )}
          </span>
        )}
      </div>
      <Hint className="mb">
        Uninvested cash per currency, derived from deposits, withdrawals, trades and
        dividends. Resting buy orders earmark cash until they fill.
      </Hint>
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
        {report.positions.map((p) => (
          <div
            key={p.currency}
            style={{
              background: "var(--panel-2)",
              border: "1px solid var(--border)",
              borderRadius: 10,
              padding: "12px 16px",
              minWidth: 220,
              flex: "1 1 220px",
            }}
          >
            <div style={{ display: "flex", alignItems: "baseline", gap: 8 }}>
              <span className="ccy-tag">{p.currency}</span>
              <span
                style={{
                  fontSize: 22,
                  fontWeight: 700,
                  color: p.balance < 0 ? "var(--red)" : "var(--text)",
                }}
              >
                {fmtMoney(p.balance, p.currency)}
              </span>
              {p.currency !== report.base_currency && p.balance_base != null && (
                <span className="muted">≈ {fmtMoney(p.balance_base)}</span>
              )}
            </div>
            <div className="muted" style={{ fontSize: 11, marginTop: 6 }}>
              {breakdown(p) || "No activity"}
            </div>
            {p.reserved > 0 && (
              <>
                {/* free vs order-earmarked split of the balance */}
                <div
                  className="bar-track"
                  style={{ display: "flex", marginTop: 8, overflow: "hidden" }}
                >
                  <div
                    style={{
                      width: `${Math.min((p.reserved / Math.max(p.balance, p.reserved)) * 100, 100)}%`,
                      background: "var(--amber)",
                      height: "100%",
                      marginRight: p.free > 0 ? 2 : 0,
                    }}
                  />
                  {p.free > 0 && (
                    <div
                      style={{
                        width: `${(p.free / p.balance) * 100}%`,
                        background: "var(--accent, #6366f1)",
                        height: "100%",
                        opacity: 0.75,
                      }}
                    />
                  )}
                </div>
                <div style={{ fontSize: 11, marginTop: 5 }}>
                  <span style={{ color: "var(--amber)" }}>■</span>{" "}
                  <span className="muted">
                    reserved for orders {fmtMoney(p.reserved, p.currency)}
                  </span>
                  {" · "}
                  <span style={{ color: "var(--accent, #6366f1)" }}>■</span>{" "}
                  <span
                    className={p.free < 0 ? undefined : "muted"}
                    style={p.free < 0 ? { color: "var(--red)" } : undefined}
                  >
                    free {fmtMoney(p.free, p.currency)}
                    {p.free < 0 ? " — orders exceed this cash" : ""}
                  </span>
                </div>
              </>
            )}
            {p.incoming > 0 && (
              <div className="muted" style={{ fontSize: 11, marginTop: 4 }}>
                → incoming from resting sells {fmtMoney(p.incoming, p.currency)}
              </div>
            )}
          </div>
        ))}
      </div>
      {anyNegative && (
        <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>
          A negative balance usually means your broker auto-converted from another
          currency (e.g. a EUR top-up funding a USD trade). Record that conversion
          as an exchange on the <Link to="/goal">Goal</Link> page
          and the balances will line up.
        </div>
      )}
    </>
  );
}

function ChartOrState({
  fetch,
  empty,
  option,
  height,
}: {
  fetch: { loading: boolean; error: string | null; data: unknown[] | null };
  empty: string;
  option: object | null;
  height: number;
}) {
  if (!fetch.data && fetch.loading) return <Spinner />;
  if (fetch.error) return <ErrorNote message={fetch.error} />;
  if (!fetch.data || fetch.data.length === 0 || !option)
    return <EmptyState icon="🛰️" title="No data yet">{empty}</EmptyState>;
  return <Chart option={option} style={{ height }} notMerge />;
}


function performanceChartOption(
  points: PerformancePoint[],
  benchLabel: string,
  shadow: Map<string, number> | null = null
) {
  const pct = (v: number | null) =>
    v == null ? "—" : `${v - 100 > 0 ? "+" : ""}${(v - 100).toFixed(2)}%`;
  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      ...TOOLTIP,
      valueFormatter: (v: number | null) => pct(v as number | null),
    },
    legend: LEGEND,
    grid: { left: 60, right: 20, top: 36, bottom: 28 },
    xAxis: {
      type: "category",
      data: points.map((p) => p.date),
      ...AXIS,
      axisLabel: X_LABEL,
    },
    yAxis: {
      type: "value",
      scale: true,
      splitLine: { lineStyle: { color: GRID } },
      axisLabel: {
        color: INK_MUTED,
        formatter: (v: number) => `${v - 100 > 0 ? "+" : ""}${(v - 100).toFixed(0)}%`,
      },
    },
    series: [
      {
        name: "Portfolio (TWR)",
        type: "line",
        data: points.map((p) => p.portfolio),
        showSymbol: false,
        lineStyle: { width: 2, color: ACCENT },
        areaStyle: { color: ACCENT_AREA },
      },
      {
        name: benchLabel,
        type: "line",
        data: points.map((p) => p.benchmark),
        showSymbol: false,
        lineStyle: { width: 1.5, color: WARM },
      },
      // The shadow book (WP6): the book that followed every call, at the
      // stated size on the call day — "with advice" beside "without".
      ...(shadow && shadow.size > 0
        ? [
            {
              name: "With advice (TWR)",
              type: "line",
              data: points.map((p) => shadow.get(p.date) ?? null),
              showSymbol: false,
              connectNulls: true,
              lineStyle: { width: 1.5, color: REF_GREEN, type: "dashed" },
            },
          ]
        : []),
    ],
  };
}

function historyChartOption(points: HistoryPoint[]) {
  const sym = currencySymbol();
  const hasDeposits = points.some((p) => p.net_deposited != null);
  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      ...TOOLTIP,
      valueFormatter: (v: number | null) =>
        v == null ? "—" : sym + Number(v).toLocaleString("en-US", { maximumFractionDigits: 0 }),
    },
    legend: LEGEND,
    // Three legend items wrap to two rows on phones — give them headroom
    // so the second row doesn't sit on the top axis label.
    grid: { left: 70, right: 20, top: hasDeposits ? 62 : 36, bottom: 28 },
    xAxis: {
      type: "category",
      data: points.map((p) => p.date),
      ...AXIS,
      axisLabel: X_LABEL,
    },
    yAxis: {
      type: "value",
      scale: true,
      splitLine: { lineStyle: { color: GRID } },
      axisLabel: {
        color: INK_MUTED,
        formatter: (v: number) => sym + v.toLocaleString("en-US"),
      },
    },
    series: [
      {
        name: "Portfolio value",
        type: "line",
        data: points.map((p) => p.value),
        showSymbol: false,
        lineStyle: { width: 2, color: ACCENT },
        areaStyle: { color: ACCENT_AREA },
      },
      {
        name: "Invested capital",
        type: "line",
        data: points.map((p) => p.cost_basis),
        showSymbol: false,
        lineStyle: { width: 1.5, type: "dashed", color: INK_MUTED },
      },
      // Net external cash — steps up on deposit days, down on withdrawals.
      // Absent entirely when no flows are recorded (every point null).
      ...(hasDeposits
        ? [
            {
              name: "Net deposited",
              type: "line" as const,
              step: "end" as const,
              data: points.map((p) => p.net_deposited),
              showSymbol: false,
              lineStyle: { width: 1.5, type: "dotted" as const, color: WARM },
            },
          ]
        : []),
    ],
  };
}

