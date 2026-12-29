import { useState } from "react";
import { Link } from "react-router";
import Chart from "../components/Chart";
import {
  api,
  CashReport,
  HistoryPoint,
  MoodReport,
  PerformancePoint,
  PortfolioSummary,
  RiskReport,
} from "../api/client";
import { headlineTheme } from "../components/Themes";
import { useFetch } from "../hooks/useFetch";
import useHeldHeight from "../hooks/useHeldHeight";
import usePhone from "../hooks/usePhone";
import {
  currencySymbol,
  fmtDay,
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
import { PERIODS, windowHistory, windowPerformance, windowShadow } from "../chartWindow";
import { AddCashFlow, AddCashFlowButton } from "../components/CashFlowForms";
import ContributionPanel from "../components/ContributionPanel";
import PeriodPills from "../components/PeriodPills";
import { adviceLine } from "../adviceLine";
import { moodTile } from "../newsMood";
import { allocationRows } from "../allocation";
import { BENCHMARKS, benchmarkName } from "../benchmarks";
import { AsOf, EmptyState, ErrorNote, Hint, Spinner, StatCard } from "../components/ui";
import {
  ACCENT,
  ACCENT_AREA,
  AXIS,
  GRID,
  INK,
  INK_MUTED,
  LEGEND,
  REF_GREEN,
  TOOLTIP,
  WARM,
  X_LABEL,
} from "../chartTheme";

/** An answer that is in, or failed: nothing more to wait for. */
const settled = (f: { data: unknown; error: string | null }) => f.data != null || f.error != null;

export default function Dashboard() {
  const phone = usePhone();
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
  const [explaining, setExplaining] = useState(false);
  // A One Button run may have extracted new calls — bump to refetch the
  // Today table with everything else.
  const [todayVersion, setTodayVersion] = useState(0);

  const benchmark = settings.data?.benchmark ?? "SPY";
  const benchLabel = benchmarkName(benchmark);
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

  // The Refresh button: force a LIVE quote pull server-side (reads otherwise serve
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

  // Every box stands in its place from the first paint and is filled in as the
  // answers come (2026-12-29): nothing on the page moves while it loads.
  const s = summary.data;
  const strip = useHeldHeight<HTMLDivElement>("strip", settled(summary) && settled(risk) && settled(mood));
  const tiles = useHeldHeight<HTMLDivElement>("tiles", settled(summary)); // the strip is no box on a phone
  const perfBox = useHeldHeight<HTMLDivElement>("perf", settled(performance) && settled(shadow));
  const cashBox = useHeldHeight<HTMLDivElement>("cash", settled(cash));

  if (!s && summary.error) return <ErrorNote message={summary.error} />;

  // Deposits-only portfolios (cash recorded, nothing bought yet) still have
  // real money — show the normal dashboard, not the empty state.
  const hasCash = s?.cash_total != null && s.cash_total !== 0;
  if (s && s.holdings_count === 0 && s.realized_pnl === 0 && s.dividends === 0 && !hasCash) {
    return (
      <>
        <h1 className="page-title">Dashboard</h1>
        <div className="panel">
          <EmptyState title="No holdings yet">
            Add your first buy on the <Link to="/portfolio">Portfolio</Link> page and
            your dashboard will come to life, or go back to the{" "}
            <Link to="/welcome">welcome page</Link>.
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

  return (
    <div className="dash">
      <div className="row-split dash-head">
        <div>
          <h1 className="page-title">Dashboard</h1>
          <p className="page-sub">
            Your portfolio at a glance{s && `, in ${s.base_currency}`}.
            <AsOf at={summary.updatedAt} />
          </p>
        </div>
        <div className="page-actions">
          <div className="page-btns">
          <button
            type="button"
            className="ghost"
            aria-expanded={explaining}
            onClick={() => setExplaining((v) => !v)}
          >
            {explaining ? "Hide" : "What do these mean?"}
          </button>
          <button
            className="ghost"
            onClick={() => void refreshLive()}
            disabled={refreshing}
            title="Pull live quotes now (they otherwise refresh in the background every ~15 min)"
          >
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
          </div>
          <div className="muted fetch-note">
            Last fetch {lastQuote} · auto ~15 min
          </div>
        </div>
      </div>

      {summary.error && <ErrorNote message={summary.error} />}
      {explaining && <FigureGuide />}

      {/* The eight figures as one strip: the four that matter most, then the
          secondary ones (2026-09-09 review F11; a row of small tiles on a
          phone), each a link where it has a page of its own. All eight are
          always there, in columns that do not depend on the figures. */}
      <div className="dash-strip" ref={strip.ref} style={strip.style}>
        <div className="grid stat-cards" ref={tiles.ref} style={tiles.style}>
          <MainTiles s={s} />
        </div>
        <div className="grid stat-cards secondary">
          <SecondaryTiles s={s} />
          <ThemeTile risk={risk.data} failed={risk.error != null} />
          <MoodTile mood={mood.data} failed={mood.error != null} />
        </div>
      </div>

      {s && s.unpriced_count > 0 && (
        <div className="warn-note">
          No live price for {s.unpriced_tickers.join(", ")} — excluded from value
          and P&L totals. Check the ticker symbol(s) or try again in a minute.
        </div>
      )}
      {s && s.unconverted_tickers.length > 0 && (
        <div className="warn-note">
          No exchange rate for {s.unconverted_tickers.join(", ")}: realized gains and dividends left out.
        </div>
      )}

      {/* Two columns on a desktop, one list on a phone (look.css). On the left
          what to do today: the standing calls, most urgent first (2026-09-06
          review, U1), the run and the brief; the full table with its tickets
          and buttons lives on the Adviser page. On the right how the book did:
          one period control, in the first panel, drives all three. */}
      <div className="dash-cols">
        <div className="dash-side">
          <TodayPanel compact hideWhenEmpty linkToAdvisor version={todayVersion} />
          <OneButtonPanel onComplete={reloadAll} />
          <DailyBriefCard data={brief.data} error={brief.error} onReload={brief.reload} />
          <AllocationPanel risk={risk.data} failed={risk.error != null} />
        </div>

        <div className="dash-main">
          <div className="panel perf-panel" ref={perfBox.ref} style={perfBox.style}>
            <div className="row-split">
              <h3>
                Performance vs {benchLabel} <span className="h-note">deposits excluded</span>
              </h3>
              <div className="perf-controls">
                <PeriodPills value={periodDays} onChange={setPeriodDays} />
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
                <button
                  type="button"
                  className="ghost"
                  onClick={() => setSharing(true)}
                  title="Render a shareable PNG of your performance — % only by default"
                >
                  Share
                </button>
              </div>
            </div>
            <Hint label="how to read it">
              Time-weighted return: adding or withdrawing cash doesn't move these lines, only
              price action and dividends do. The dashed line is the book that followed every
              suggestion of the adviser, on the day it was made — with advice and without, on one
              axis.
            </Hint>
            {benchError && <ErrorNote message={`Benchmark change failed: ${benchError}`} />}
            <ChartOrState
              fetch={performance}
              empty="Performance appears once price history is available."
              option={
                perfWindow && perfWindow.length > 0
                  ? performanceChartOption(perfWindow, benchLabel, shadowWindow, phone)
                  : null
              }
              height={234}
            />
            {shadow.data && shadow.data.calls > 0 && (
              <div
                className="muted chart-foot"
                title={shadow.data.summary}
              >
                {adviceLine(shadow.data, benchLabel)}
              </div>
            )}
            {sharing && <ShareModal onClose={() => setSharing(false)} />}
          </div>

          <div className="dash-pair">
            <div className="panel value-panel">
              <div className="row-split">
                <h3>
                  Holdings over time <span className="h-note">cash not included</span>
                </h3>
                <PeriodNote days={periodDays} />
                <PeriodPills value={periodDays} onChange={setPeriodDays} />
              </div>
              <div className="chart-fill">
                <ChartOrState
                  fetch={history}
                  empty="History appears once price data can be fetched for your holdings."
                  option={
                    histWindow && histWindow.length > 0 ? historyChartOption(histWindow) : null
                  }
                  height="100%"
                />
              </div>
            </div>
            <ContributionPanel
              periodDays={periodDays}
              onPeriod={setPeriodDays}
              version={todayVersion}
              benchmark={benchmark}
            />
          </div>

          <div className="panel cash-panel" ref={cashBox.ref} style={cashBox.style}>
            {cash.error && <ErrorNote message={cash.error} />}
            {cash.data ? (
              <CashPanel report={cash.data} onChanged={reloadAll} />
            ) : (
              !cash.error && (
                <>
                  <h3>Cash positions</h3>
                  <Spinner />
                </>
              )
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

/** The figures of the strip and the chart in plain words, opened from the page
 * heading (2026-12-24 usability test: nobody could say why they differ). */
function FigureGuide() {
  return (
    <dl className="panel figure-guide">
      <dt>Total value</dt>
      <dd>What your shares are worth now, plus the cash at your broker.</dd>
      <dt>Total P&L</dt>
      <dd>Profit or loss so far: on shares you still hold (unrealized) and on shares you
        sold (realized). Dividends are counted apart.</dd>
      <dt>Return (XIRR)</dt>
      <dd>
        What your own money earned, counting when you put it in. It starts from the prices you paid. After a year it
        is per year. Goal shows the same figure.
      </dd>
      <dt>Portfolio (TWR)</dt>
      <dd>
        The line in the chart: how well the shares did, whatever you deposited and when. It counts from the closing
        price of each day, so it differs a little from the return above. Use it to compare with the market.
      </dd>
      <dt>Risk theme</dt>
      <dd>The group of shares closest to, or furthest over, the limit you set for it.</dd>
      <dt>News mood</dt>
      <dd>
        How the articles of the last 7 days read, on the shares you hold or watch: more good ones or more bad ones. The
        market&apos;s own news is counted apart, so the two can differ.
      </dd>
    </dl>
  );
}

/** A small Allocation panel (2026-11-14 review F10): by theme, or by sector
 * when there are no themes. Fed by the Risk report the page already loads;
 * the full breakdown stays on the Risk page. */
function AllocationPanel({ risk, failed }: { risk: RiskReport | null; failed: boolean }) {
  const box = useHeldHeight<HTMLDivElement>("allocation", risk != null || failed);
  if (!risk) {
    if (failed || box.held === 0) return null;
    return (
      <div className="panel allocation-panel" style={box.style}>
        <h3>Allocation</h3>
        <Spinner />
      </div>
    );
  }
  const { by, rows } = allocationRows(risk);
  if (rows.length === 0) return null;
  return (
    <div className="panel allocation-panel" ref={box.ref}>
      <div className="row-split">
        <h3>
          Allocation by {by} <span className="h-note">cash not counted</span>
        </h3>
        <Link to="/risk" className="h-link">
          Risk details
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

/** What a tile says until its figure is in, with its second line kept free. */
const WAITING = { value: "…", sub: "\u00a0" };

const NOT_LOADED = { value: "—", sub: "couldn't load" };

/** The first four figures. With no summary yet, the same tiles, waiting. */
function MainTiles({ s }: { s: PortfolioSummary | null }) {
  // On a weekend the figure is Friday's move — "Today" would read as a live
  // market that isn't there.
  const today = isWeekendLocal() ? "Last session" : "Today";
  if (!s)
    return (
      <>
        <StatCard label="Total value" {...WAITING} />
        <StatCard label={today} {...WAITING} />
        <StatCard label="Total P&L" {...WAITING} />
        <StatCard label="Return (XIRR)" {...WAITING} />
      </>
    );
  const totalPnl = s.unrealized_pnl + s.realized_pnl;
  return (
    <>
      <StatCard
        label="Total value"
        value={fmtMoney(s.cash_total != null ? s.total_value + s.cash_total : s.total_value)}
        sub={
          s.cash_total != null
            ? `holdings ${fmtMoney(s.total_value)} + cash ${fmtMoney(s.cash_total)}`
            : `${s.holdings_count} holding${s.holdings_count === 1 ? "" : "s"}`
        }
      />
      <StatCard
        label={today}
        value={fmtMoney(s.day_change)}
        valueColor={toneColor(s.day_change_pct)}
        sub={fmtPct(s.day_change_pct)}
        subColor={toneColor(s.day_change_pct)}
      />
      <StatCard
        label="Total P&L"
        value={fmtMoney(totalPnl)}
        sub={`unrealized ${fmtMoney(s.unrealized_pnl)} · realized ${fmtMoney(s.realized_pnl)}`}
        valueColor={toneColor(totalPnl)}
      />
      <StatCard
        label="Return (XIRR)"
        value={s.xirr_pct != null ? fmtPct(s.xirr_pct) : "—"}
        sub={
          (s.xirr_annualized ? "money-weighted p.a." : "money-weighted") +
          (s.xirr_since ? ` · since ${s.xirr_since}` : "")
        }
        valueColor={toneColor(s.xirr_pct)}
      />
    </>
  );
}

function SecondaryTiles({ s }: { s: PortfolioSummary | null }) {
  return (
    <>
      <StatCard
        label="Unrealized P&L"
        value={s ? fmtMoney(s.unrealized_pnl) : WAITING.value}
        sub={
          !s
            ? WAITING.sub
            : Math.abs(s.unrealized_fx_pnl) >= 0.005
              ? `${fmtPct(s.unrealized_pnl_pct)} · price ${fmtMoney(
                  s.unrealized_price_pnl
                )} · FX ${fmtMoney(s.unrealized_fx_pnl)}`
              : fmtPct(s.unrealized_pnl_pct)
        }
        valueColor={s ? toneColor(s.unrealized_pnl) : undefined}
      />
      <Link
        to="/portfolio#income"
        title="Open Income on the Portfolio page: by month, by holding and the next 12 months"
      >
        <StatCard label="Dividends" value={s ? fmtMoney(s.dividends) : WAITING.value} />
      </Link>
    </>
  );
}

/** The themes tile (2026-11-01; was the one "Risk cluster" tile): the
 * theme nearest its cap — or furthest over it — and how many others are
 * above theirs; with no cap anywhere, the largest theme. Opens /risk. With
 * no themes it says so: a tile that comes and goes would move the others. */
export function ThemeTile({ risk, failed }: { risk: RiskReport | null; failed: boolean }) {
  const themes = risk?.themes ?? [];
  const t = headlineTheme(themes);
  if (!t)
    return (
      <Link to="/risk">
        <StatCard
          label="Risk theme"
          {...(risk ? { value: "—", sub: "no themes set" } : failed ? NOT_LOADED : WAITING)}
        />
      </Link>
    );
  const over = t.cap_pct != null && t.pct > t.cap_pct;
  const othersOver = themes.filter(
    (x) => x.id !== t.id && x.cap_pct != null && x.pct > x.cap_pct
  ).length;
  const sub =
    t.name +
    (t.cap_pct != null ? ` · ${over ? "above" : "within"} ${fmtPct1(t.cap_pct)} cap` : "") +
    (othersOver ? ` · ${othersOver} more above cap` : "");
  return (
    <Link to="/risk">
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

/** How the week's news reads: on the shares you hold or watch, and beside it on
 * the market, which is counted apart (2026-12-29; an average before, which said
 * "bullish" nearly always). */
export function MoodTile({ mood, failed }: { mood: MoodReport | null; failed: boolean }) {
  const week = mood?.yours_week;
  const tile = mood
    ? moodTile(mood.yours_week, mood.market_week, mood.bullish + mood.neutral + mood.bearish > 0)
    : failed
      ? NOT_LOADED
      : WAITING;
  return (
    <Link to="/news">
      <StatCard
        label="News mood"
        {...tile}
        title={
          week
            ? `The last 7 days on the shares you hold or watch: ${week.good} good, ${week.neutral} neutral, ${week.bad} bad articles`
            : undefined
        }
        valueColor={week && week.tone !== "mixed" ? (week.net > 0 ? "var(--green)" : "var(--red)") : undefined}
      />
    </Link>
  );
}

export function CashPanel({ report, onChanged }: { report: CashReport; onChanged: () => void }) {
  const [adding, setAdding] = useState(false);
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
        <div className="cash-head">
          {report.has_flows && report.total_base != null && (
            <span className="h-figures">
              Total ≈ <b>{fmtMoney(report.total_base)}</b>
              {report.total_free_base != null &&
                report.total_free_base !== report.total_base && (
                  <>
                    {" · free "}
                    <b>{fmtMoney(report.total_free_base)}</b>
                  </>
                )}
            </span>
          )}
          <AddCashFlowButton open={adding} onToggle={() => setAdding((v) => !v)} />
        </div>
      </div>
      <Hint>
        Uninvested cash per currency, derived from deposits, withdrawals, trades and
        dividends. Resting buy orders earmark cash until they fill. The deposits and
        withdrawals themselves are listed on the Goal page.
      </Hint>
      {adding && <AddCashFlow onSaved={onChanged} baseCurrency={report.base_currency} />}
      {!report.has_flows && (
        <EmptyState title="No deposits recorded yet">
          Add your deposits here, or import your broker statement in{" "}
          <Link to="/settings#import">Settings</Link>, and your uninvested cash per currency
          appears.
        </EmptyState>
      )}
      {/* One line per currency: the balance, what it is worth in the base
          currency, where it came from, and how much of it orders hold. */}
      {report.has_flows && (
        <div className="cash-list">
          {report.positions.map((p) => (
            <div key={p.currency} className="cash-row">
              <span className="cash-ccy">{p.currency}</span>
              <span className={"cash-balance" + (p.balance < 0 ? " short" : "")}>
                {fmtMoney(p.balance, p.currency)}
              </span>
              <span className="cash-base">
                {p.currency !== report.base_currency && p.balance_base != null &&
                  `≈ ${fmtMoney(p.balance_base)}`}
              </span>
              <span className="cash-flows">
                {breakdown(p) || "No activity"}
                {p.incoming > 0 &&
                  ` · incoming from resting sells ${fmtMoney(p.incoming, p.currency)}`}
              </span>
              {p.reserved > 0 && (
                <span className="cash-split">
                  {/* free vs order-earmarked split of the balance */}
                  <span className="cash-bar" aria-hidden="true">
                    <span
                      className="held"
                      style={{
                        width: `${Math.min((p.reserved / Math.max(p.balance, p.reserved)) * 100, 100)}%`,
                      }}
                    />
                    {p.free > 0 && (
                      <span className="free" style={{ width: `${(p.free / p.balance) * 100}%` }} />
                    )}
                  </span>
                  <span>
                    reserved for orders <b>{fmtMoney(p.reserved, p.currency)}</b>
                    {" · "}
                    <span className={p.free < 0 ? "short" : undefined}>
                      free <b>{fmtMoney(p.free, p.currency)}</b>
                      {p.free < 0 ? " — orders exceed this cash" : ""}
                    </span>
                  </span>
                </span>
              )}
            </div>
          ))}
        </div>
      )}
      {report.has_flows && anyNegative && (
        <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>
          A negative balance usually means your broker auto-converted from another
          currency (e.g. a EUR top-up funding a USD trade). Record that conversion
          with Add cash flow, as an exchange, and the balances will line up.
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
  height: number | string;
}) {
  if (!fetch.data && fetch.loading)
    return (
      <div style={{ height }}>
        <Spinner />
      </div>
    );
  if (fetch.error) return <ErrorNote message={fetch.error} />;
  if (!fetch.data || fetch.data.length === 0 || !option)
    return <EmptyState title="No data yet">{empty}</EmptyState>;
  return <Chart option={option} style={{ height }} notMerge />;
}

/** On a desktop the period pills sit in the first panel only; the panels that
 * follow them say which period they show. A phone keeps the pills in each. */
function PeriodNote({ days }: { days: number | null }) {
  const label = PERIODS.find((p) => p.days === days)?.label;
  return (
    <span className="h-note period-note hide-sm">
      {days == null || !label ? "since the start" : `last ${label}`}
    </span>
  );
}

/** A legend that also reads out each line's last value in the window, so the
 * chart answers "how much" without a hover. `short` names keep the three on one
 * line where it is narrow; the tooltip has the full ones. */
function legendWithLast(last: Record<string, string | null>, short: Record<string, string> | null) {
  return {
    ...LEGEND,
    left: 0,
    padding: [2, 0],
    textStyle: { color: INK_MUTED, fontSize: 12, rich: { v: { color: INK, fontSize: 12, fontWeight: 600 } } },
    formatter: (name: string) => {
      const label = short?.[name] ?? name;
      return last[name] ? `${label}  {v|${last[name]}}` : label;
    },
  };
}

const lastOf = (values: (number | null | undefined)[]) => {
  for (let i = values.length - 1; i >= 0; i--) if (values[i] != null) return values[i] as number;
  return null;
};

/** The scale sits on the right, beside today's end of the lines. */
const valueAxis = (formatter: (v: number) => string) => ({
  type: "value",
  scale: true,
  position: "right",
  splitNumber: 4,
  splitLine: { lineStyle: { color: GRID } },
  axisLabel: { color: INK_MUTED, fontSize: 11.5, formatter },
});

const dateAxis = (dates: string[]) => ({
  type: "category",
  boundaryGap: false,
  data: dates,
  ...AXIS,
  axisTick: { show: false },
  axisLabel: { ...X_LABEL, showMinLabel: true, alignMinLabel: "left", fontSize: 11.5, formatter: (iso: string) => fmtDay(iso) },
});

function performanceChartOption(
  points: PerformancePoint[],
  benchLabel: string,
  shadow: Map<string, number> | null = null,
  phone = false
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
    legend: legendWithLast({
      "Portfolio (TWR)": pct(lastOf(points.map((p) => p.portfolio))),
      [benchLabel]: pct(lastOf(points.map((p) => p.benchmark))),
      "With the adviser": shadow ? pct(lastOf(points.map((p) => shadow.get(p.date)))) : null,
    }, phone ? { "Portfolio (TWR)": "Portfolio", "With the adviser": "Adviser" } : null),
    grid: { left: 4, right: 48, top: 30, bottom: 22 },
    xAxis: dateAxis(points.map((p) => p.date)),
    yAxis: valueAxis((v) => `${v - 100 > 0 ? "+" : ""}${(v - 100).toFixed(0)}%`),
    series: [
      {
        name: "Portfolio (TWR)",
        type: "line",
        data: points.map((p) => p.portfolio),
        showSymbol: false,
        lineStyle: { width: 1.75, color: ACCENT },
        areaStyle: { color: ACCENT_AREA },
        z: 4, // over the others (a line's own default is 3)
      },
      {
        name: benchLabel,
        type: "line",
        data: points.map((p) => p.benchmark),
        showSymbol: false,
        lineStyle: { width: 1.25, color: WARM },
      },
      // The shadow book (WP6): the book that followed every call, at the
      // stated size on the call day — "with advice" beside "without".
      ...(shadow && shadow.size > 0
        ? [
            {
              name: "With the adviser",
              type: "line",
              data: points.map((p) => shadow.get(p.date) ?? null),
              showSymbol: false,
              connectNulls: true,
              lineStyle: { width: 1.25, color: REF_GREEN, type: "dashed" },
            },
          ]
        : []),
    ],
  };
}

function historyChartOption(points: HistoryPoint[]) {
  const sym = currencySymbol();
  const hasDeposits = points.some((p) => p.net_deposited != null);
  const money = (v: number | null) =>
    v == null ? "—" : sym + Number(v).toLocaleString("en-US", { maximumFractionDigits: 0 });
  return {
    backgroundColor: "transparent",
    tooltip: { trigger: "axis", ...TOOLTIP, valueFormatter: money },
    legend: legendWithLast({
      "Holdings": money(lastOf(points.map((p) => p.value))),
      "Cost": money(lastOf(points.map((p) => p.cost_basis))),
      "Deposited": money(lastOf(points.map((p) => p.net_deposited))),
    }, null),
    grid: { left: 4, right: 56, top: 30, bottom: 22 },
    xAxis: dateAxis(points.map((p) => p.date)),
    yAxis: valueAxis((v) => sym + v.toLocaleString("en-US")),
    series: [
      {
        name: "Holdings",
        type: "line",
        data: points.map((p) => p.value),
        showSymbol: false,
        lineStyle: { width: 1.75, color: ACCENT },
        areaStyle: { color: ACCENT_AREA },
        z: 4, // over the others (a line's own default is 3)
      },
      {
        name: "Cost",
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
              name: "Deposited",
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

