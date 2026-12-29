import { api, ContributionReport } from "../api/client";
import { cutoff, PERIODS } from "../chartWindow";
import { nothingMoved, topMovers, windowLabel } from "../contribution";
import { fmtPct, toneColor } from "../format";
import { useFetch, useReloadOn } from "../hooks/useFetch";
import useHeldHeight from "../hooks/useHeldHeight";
import PeriodPills from "./PeriodPills";
import { ErrorNote, Hint, Spinner } from "./ui";

/** The period pill the server knows (1mo, 3mo, 6mo, 1y, all). */
export function periodKey(days: number | null): string {
  return (PERIODS.find((p) => p.days === days)?.label ?? "All").toLowerCase();
}

function pp(v: number): string {
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}`;
}

function MoverList({
  title,
  rows,
  scale,
}: {
  title: string;
  rows: { ticker: string; contribution_pp: number }[];
  scale: number;
}) {
  return (
    <div className="mover-col">
      <div className="muted mover-title">{title}</div>
      {rows.length === 0 && <div className="muted small">None in this period.</div>}
      {rows.map((r) => (
        <div className="mover-row" key={r.ticker}>
          <span className="mover-name">{r.ticker}</span>
          <span className="mover-track" aria-hidden="true">
            <span
              className="mover-bar"
              style={{
                width: `${Math.max(3, (Math.abs(r.contribution_pp) / scale) * 100)}%`,
                background: r.contribution_pp > 0 ? "var(--green)" : "var(--red)",
              }}
            />
          </span>
          <span className="mover-val" style={{ color: toneColor(r.contribution_pp) }}>
            {pp(r.contribution_pp)}
          </span>
        </div>
      ))}
    </div>
  );
}

/** The report as drawn (pure given the data, for the tests). */
export function ContributionBody({ report }: { report: ContributionReport }) {
  if (report.twr_pct == null) {
    return (
      <div className="muted" style={{ fontSize: 13 }}>
        No priced history in this period yet. This fills in once the book has prices to measure.
      </div>
    );
  }
  const m = topMovers(report.contributions);
  const scale = Math.max(
    0.01,
    ...m.gains.map((r) => r.contribution_pp),
    ...m.losses.map((r) => -r.contribution_pp),
  );
  return (
    <>
      {nothingMoved(report) ? (
        <div className="muted" style={{ fontSize: 13, margin: "6px 0" }}>
          Nothing moved in this period: no holding changed the return.
        </div>
      ) : (
        <div className="mover-grid">
          <MoverList title="Biggest gains" rows={m.gains} scale={scale} />
          <MoverList title="Biggest losses" rows={m.losses} scale={scale} />
        </div>
      )}
      {m.otherCount > 0 && (
        <div className="muted small" style={{ marginTop: 6 }}>
          {m.otherCount} other {m.otherCount === 1 ? "name" : "names"}: {pp(m.otherPp)}
        </div>
      )}
      <div className="mover-total row-split">
        <span>
          <strong>Total</strong>{" "}
          <span className="muted small">{windowLabel(report.anchor, report.as_of)}</span>
        </span>
        <strong style={{ color: toneColor(report.twr_pct) }}>{fmtPct(report.twr_pct)}</strong>
      </div>
      {report.unpriced.length > 0 && (
        <div className="small" style={{ marginTop: 6, color: "var(--amber)" }}>
          No price history for {report.unpriced.join(", ")}: left out here and in the chart's return.
        </div>
      )}
    </>
  );
}

/** What makes the panel ask the server again: the pill (and the cutoff it
 * gives today), a reload of the whole dashboard, and the benchmark, whose
 * trading days are part of the chart's day grid. */
export function contributionDeps(periodDays: number | null, version: number, benchmark: string) {
  // `deps` change what is asked for; `refresh` asks the same again, with the
  // figures kept on screen.
  return { deps: [periodDays, cutoff(periodDays)], refresh: [version, benchmark] };
}

/** Stage 10 (E3): which names made the period's return. The period pills are
 * the Dashboard's (one state), and the cutoff sent is the chart's own, so the
 * total here is the chart's return for the same window. */
export default function ContributionPanel({
  periodDays,
  onPeriod,
  version,
  benchmark,
}: {
  periodDays: number | null;
  onPeriod: (days: number | null) => void;
  /** Bumped when the dashboard reloads everything. */
  version: number;
  /** The chart's benchmark: its trading days are part of the day grid, so a
   * change can move the window's first day. Asked again when it changes,
   * like the performance chart, so the total stays the chart's return. */
  benchmark: string;
}) {
  const since = cutoff(periodDays);
  const { deps, refresh } = contributionDeps(periodDays, version, benchmark);
  const report = useFetch(() => api.contribution(periodKey(periodDays), since), deps);
  useReloadOn(refresh, report.reload);
  const box = useHeldHeight<HTMLDivElement>("contribution", report.data != null || report.error != null);
  return (
    <div className="panel contribution-panel" ref={box.ref} style={box.style}>
      <div className="row-split">
        <h3>What moved it</h3>
        <span className="h-note period-note hide-sm">percentage points</span>
        <PeriodPills value={periodDays} onChange={onPeriod} />
      </div>
      <Hint label="how to read it">
        Each name's share of the period's return, in percentage points. They add up to the
        total, which is the same time-weighted return as the performance chart for this
        period: deposits and withdrawals don't count, dividends do (credited to the name that
        paid them), and a position you closed in the period still shows. A figure includes
        the currency effect and fees, so a name in another currency moves with its exchange
        rate. Names with no price history are left out, as they are in the chart.
      </Hint>
      {report.loading && !report.data ? (
        <Spinner />
      ) : report.error ? (
        <ErrorNote message={report.error} />
      ) : (
        report.data && <ContributionBody report={report.data} />
      )}
    </div>
  );
}
