import { ACCENT, ACCENT_2, ACCENT_AREA, DOWN, GRID, INK, INK_MUTED, LINE, SURFACE_2, UP, WARM, X_LABEL } from "../chartTheme";
import { FormEvent, useState } from "react";
import Chart from "../components/Chart";
import CollapsePanel from "../components/CollapsePanel";
import PeriodPills from "../components/PeriodPills";
import { api, GoalEta, GoalPlan, GoalReport, GoalTrackResponse } from "../api/client";
import Icon from "../components/Icons";
import { useFetch } from "../hooks/useFetch";
import { deleteWithUndo, useVisible } from "../hooks/useDeletes";
import { useSort } from "../hooks/useSort";
import { currencySymbol, fmtCompact, fmtDay, fmtMoney, fmtMonth, fmtPct, fmtPct1, fmtTime, todayLocalISO, toneColor } from "../format";
import { PageHead, Field, ErrorNote, Fold, Hint, SortTh, Spinner, StatCard } from "../components/ui";
import { exchangeLabel, groupFlows, kindLabel, tagFor } from "../cashLedger";
import OutsideAssets from "../components/OutsideAssets";
import { inView, inflationSentence } from "../goalAssets";
import { say } from "../savedNotes";
import { AddCashFlow, AddCashFlowButton, CashFlowEditForm } from "../components/CashFlowForms";
import ConductPanel from "../components/ConductPanel";
import ExchangeOffers from "../components/ExchangeOffers";

const RECENT_FLOWS = 5;

export default function Goal() {
  const goal = useFetch(() => api.goal(), []);
  const flows = useFetch(() => api.cashflows(), []);
  const offers = useFetch(() => api.pairCandidates(), []);
  const [editing, setEditing] = useState<number | null>(null);
  const [adding, setAdding] = useState(false);
  // Plan vs actual series (2026-09-14): its own read — it replays the value
  // history, which the page's summary read does not need.
  const track = useFetch(() => api.goalTrack(), []);
  // A delete waiting for its 10 seconds (F6) keeps the row hidden, even across a refetch.
  const flowRows = useVisible("cashflow", flows.data ?? []);
  const flowSort = useSort(flows.data ? flowRows : flows.data);
  const lines = groupFlows(flowSort.rows);
  // Failures of the per-row delete, surfaced above the flows table.
  // The deposit list shows the latest few; the rest unfolds (review F26).
  const [showAllFlows, setShowAllFlows] = useState(false);
  // With an inflation rate set, the projection can be read in today's money
  // (real) or in the money of each month (nominal) — E5.
  const [real, setReal] = useState(true);
  const [flowError, setFlowError] = useState<string | null>(null);

  const reloadAll = () => {
    goal.reload();
    flows.reload();
    offers.reload();
    track.reload();
  };

  // A spinner only while there is nothing to show: swapping the page for one
  // on a reload lost whatever was half-typed (2026-12-22 review).
  if (!goal.data) return goal.error ? <ErrorNote message={goal.error} /> : <Spinner label="Loading goal…" />;
  const g = goal.data;
  // The P&L card's number is wealth minus net deposits, so RSU grants land
  // in it at their vest value — say so, or the "P&L" reads as market return.
  const rsuNote =
    g.rsu_vest_value != null && g.rsu_vest_value > 0
      ? ` · includes RSU grants at vest value (${fmtMoney(g.rsu_vest_value)})`
      : "";

  return (
    <>
      <PageHead title="Goal" sub={`in ${g.base_currency}`} at={goal.updatedAt} />
      {goal.error && <ErrorNote message={goal.error} />}

      {g.currency?.mismatch && (
        <div className="warn-note" role="status" style={{ marginBottom: 14 }}>
          This goal was set in {g.currency.goal}, but the base currency is now {g.base_currency}. The target and
          the monthly plan were not converted: they read as {g.base_currency} as typed. Save the target or the plan
          again in {g.base_currency} to clear this, or switch the base back to {g.currency.goal}.
        </div>
      )}

      {/* Progress first, the target's form folded under its summary
          (2026-09-09 mobile review F25): the page you open to see how far
          you are used to open on three inputs and a Save button. Without a
          target the form is the page, open. */}
      {g.config.target_amount == null && (
        <div className="panel">
          <h3>Target</h3>
          <GoalConfigForm key={JSON.stringify(g.config)} goal={g} onSaved={reloadAll} />
        </div>
      )}

      {g.config.target_amount != null && (
        <>
          <div className="grid stat-cards six">
            <StatCard
              label="Progress"
              value={fmtPct1(g.progress_pct)}
              sub={`${fmtCompact(g.total_wealth)} of ${fmtCompact(g.config.target_amount)}${
                g.cash_total != null ? " · incl. cash" : ""
              }${g.outside.count > 0 ? " · incl. assets outside the broker" : ""}`}
            />
            <StatCard
              label="Net deposited"
              value={fmtMoney(g.cash_flows.net)}
              sub="deposits − withdrawals, today's FX"
              title="Deposits minus withdrawals, each converted at today's rate — so the figure moves with the exchange rate even on days without a deposit; cash left uninvested then cancels against it exactly. Interest and rewards are not money put in (they count as gains in the P&L), and a currency exchange is never a deposit."
            />
            <StatCard
              label="P&L vs net deposits"
              value={g.invested_pnl == null ? "—" : fmtMoney(g.invested_pnl)}
              subColor={toneColor(g.invested_pnl)}
              sub={
                (g.cash_total != null
                  ? "holdings + cash − net deposits"
                  : "portfolio value − net deposits (cash not derivable)") + rsuNote
              }
            />
            <StatCard
              label="Avg monthly net deposit"
              value={
                g.cash_flows.avg_monthly_net == null
                  ? "—"
                  : fmtMoney(g.cash_flows.avg_monthly_net)
              }
              sub={
                g.cash_flows.months_active
                  ? `over ${g.cash_flows.months_active} completed month${
                      g.cash_flows.months_active === 1 ? "" : "s"
                    }`
                  : "no completed month yet"
              }
              title="Net deposits divided by the completed calendar months since the first one — the half-finished current month is left out, so the figure can't sag mid-month"
            />
            <StatCard
              label="Return (XIRR)"
              value={g.realized_return ? fmtPct(g.realized_return.pct) : "—"}
              sub={
                g.realized_return
                  ? `${g.realized_return.annualized ? "money-weighted p.a." : "money-weighted, cumulative"} · vs ${
                      g.config.expected_return_pct
                    }% assumed`
                  : "no priced history yet"
              }
              subColor={toneColor(g.realized_return?.pct ?? null)}
              title="The book's own money-weighted return (XIRR) since the first trade, to read beside the assumed rate — under a year it is cumulative, not annualized, so a good month doesn't extrapolate"
            />
            {g.required && !g.reached ? (
              <StatCard
                label="Required / month"
                value={g.required.monthly == null ? "Not reachable" : fmtMoney(g.required.monthly)}
                sub={`for ${fmtMonth(g.required.date)} · ${g.required.months} months at ${g.config.expected_return_pct}%${
                  g.required.target_at_date != null
                    ? ` · aiming at ${fmtCompact(g.required.target_at_date)}, the target after inflation`
                    : ""
                }`}
                title="The level monthly contribution that carries today's total wealth to the target by the target date at the expected return — the inverse of the ETA question; the Contribution plan tracks this amount unless you typed your own"
              />
            ) : (
              <StatCard
                label="ETA (expected)"
                value={
                  g.reached
                    ? "Reached ✓"
                    : g.eta.expected?.years != null
                      ? `${g.eta.expected.years} yrs`
                      : "—"
                }
                sub={
                  g.reached
                    ? "total wealth is at the target"
                    : g.eta.expected?.date
                      ? `${fmtMonth(g.eta.expected.date)} · from today's wealth${
                          g.inflation?.target_at_eta != null
                            ? ` · needs ${fmtCompact(g.inflation.target_at_eta)} by then`
                            : ""
                        }`
                      : g.inflation
                        ? "the rising target is not reached within 40 years"
                        : undefined
                }
                title="From today's total wealth along the plan's amounts at the expected return — the plan's own path from its start reaches the target on its own date, under Plan vs actual"
              />
            )}
          </div>

          {!g.reached && outOfReachNote(g.required) && (
            <div className="warn-note" role="status" style={{ marginTop: 14 }}>
              {outOfReachNote(g.required)}
            </div>
          )}

          {g.plan_tracking && <PlanTrackingPanel pt={g.plan_tracking} schedule={g.schedule} track={g.track} />}

          {g.plan && g.track && <PlanVsActualPanel g={g} track={track.data ?? null} />}

          {g.progress_pct != null && (
            <div className="panel mt">
              <div className="row-split" style={{ marginBottom: 6 }}>
                <h3 style={{ margin: 0 }}>Progress to target</h3>
                <span className="muted">
                  {fmtMoney(g.total_wealth)} / {fmtMoney(g.config.target_amount)}
                </span>
              </div>
              <div className="bar-track" style={{ height: 14 }}>
                <div
                  className="bar-fill"
                  style={{
                    width: `${Math.min(g.progress_pct, 100)}%`,
                    background: "var(--accent)",
                  }}
                />
              </div>
              {g.cash_total != null && (
                <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
                  Holdings {fmtMoney(g.current_value)} + cash {fmtMoney(g.cash_total)}
                  {g.outside.count > 0 && <> + outside the broker {fmtMoney(g.outside.total)}</>}
                </div>
              )}
              {g.milestone && <MilestoneBlock ms={g.milestone} />}
            </div>
          )}

          {g.projections.length > 0 && (
            <div className="panel mt">
              <div className="row-split" style={{ marginBottom: 6 }}>
                <h3 style={{ margin: 0 }}>Projection</h3>
                {g.inflation && (
                  <div style={{ display: "inline-flex", gap: 4 }} role="group" aria-label="Projection in real or nominal money">
                    {[
                      { label: "Real (today's money)", on: true },
                      { label: "Nominal", on: false },
                    ].map((o) => (
                      <button
                        key={o.label}
                        type="button"
                        className={"ghost" + (real === o.on ? " active" : "")}
                        style={{ padding: "5px 10px", fontSize: 12 }}
                        aria-pressed={real === o.on}
                        onClick={() => setReal(o.on)}
                      >
                        {o.label}
                      </button>
                    ))}
                  </div>
                )}
              </div>
              {g.inflation && (
                <div className="muted" style={{ fontSize: 13, marginBottom: 8 }}>
                  {inflationSentence(g.inflation, (v) => fmtMoney(v), g.reached)}{" "}
                  {real
                    ? "Real view: every figure is shown in today's money, so the target stays flat."
                    : "Nominal view: the money of each month, so the target line rises."}
                </div>
              )}
              <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
                {projectionCaption(g)}{" "}
                from today's total wealth at {roundRate(g.config.expected_return_pct - 3)}% / {g.config.expected_return_pct}% /{" "}
                {roundRate(g.config.expected_return_pct + 3)}% annual return
                {g.pace != null && g.projections.some((p) => p.pace != null)
                  ? g.pace.ratio != null
                    ? `; the dotted line runs at your pace, ${Math.round(g.pace.ratio * 100)}% of the plan's amounts, at ${g.config.expected_return_pct}%`
                    : `; the dotted line runs at your average pace, ${fmtMoney(g.pace.monthly)}/month, at ${g.config.expected_return_pct}%`
                  : ""}
                {g.realized_return && g.projections.some((p) => p.realized != null)
                  ? `; the dash-dot line at that pace and your realized return, ${fmtPct(g.realized_return.pct)} a year`
                  : g.realized_return && !g.realized_return.annualized
                    ? "; a line at your realized return appears once the book is a year old"
                    : ""}
                . A model, not a promise.
              </div>
              <Chart option={projectionOption(g, real)} style={{ height: 320 }} notMerge />
              <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
                {g.reached ? (
                  <span>Target reached ✓ — the curves start above it.</span>
                ) : (
                  Object.entries(g.eta).map(([name, e]) => (
                    <span key={name} style={{ marginRight: 16 }}>
                      <strong style={{ textTransform: "capitalize" }}>{name}:</strong>{" "}
                      {e.months == null || !e.date
                        ? g.inflation
                          ? "not within 40 yrs (the target keeps rising)"
                          : "beyond 40 yrs"
                        : `${e.years} yrs (${fmtMonth(e.date)})`}
                    </span>
                  ))
                )}
              </div>
            </div>
          )}

          <CollapsePanel
            className="mt"
            title={`Change the target · ${fmtCompact(g.config.target_amount)}${
              g.config.target_date ? ` · by ${fmtMonth(g.config.target_date)}` : ""
            } · ${fmtCompact(g.assumed_monthly_contribution)}/mo${
              g.plan_source === "target_date" ? " needed" : g.plan_source === "observed" ? " observed" : ""
            } · ${g.config.expected_return_pct}%${
              g.config.inflation_pct != null ? ` · inflation ${g.config.inflation_pct}%` : ""
            }`}
          >
            <GoalConfigForm key={JSON.stringify(g.config)} goal={g} onSaved={reloadAll} />
          </CollapsePanel>
        </>
      )}

      <OutsideAssets g={g} onChanged={reloadAll} />

      <div className="panel mt">
        <div className="row-split">
          <h3>Deposits & withdrawals</h3>
          <AddCashFlowButton open={adding} onToggle={() => setAdding((v) => !v)} />
        </div>
        {adding && <AddCashFlow onSaved={reloadAll} baseCurrency={g.base_currency} />}
        <div className="panel-sub">
          Deposited {fmtMoney(g.cash_flows.deposited)} · withdrawn {fmtMoney(g.cash_flows.withdrawn)}
          <span className="muted"> · interest, rewards and exchanges not counted</span>
        </div>
        {flowError && <ErrorNote message={flowError} />}
        {flows.error && <ErrorNote message={`Cash flows failed to load: ${flows.error}`} />}
        {offers.data && <ExchangeOffers offers={offers.data} onChanged={reloadAll} onError={setFlowError} />}
        {flows.data && flowRows.length > 0 && (
          <div className="table-wrap" style={{ marginTop: 12 }}>
            <table className="cash-table">
              <thead>
                <tr>
                  <SortTh label="Date" k="date" sort={flowSort} />
                  <SortTh label="Amount" k="amount" sort={flowSort} num />
                  <SortTh label="Currency" k="currency" sort={flowSort} className="hide-sm" />
                  <SortTh label="Notes" k="notes" sort={flowSort} />
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {(showAllFlows ? lines : lines.slice(0, RECENT_FLOWS)).map((line) => {
                  const first = line.type === "exchange" ? line.out : line.flow;
                  if (editing === first.id) {
                    return (
                      <tr key={first.id}>
                        <td colSpan={5}>
                          <CashFlowEditForm
                            line={line}
                            onCancel={() => setEditing(null)}
                            onSaved={() => {
                              setEditing(null);
                              reloadAll();
                            }}
                          />
                        </td>
                      </tr>
                    );
                  }
                  return (
                    <tr key={first.id}>
                      <td title={first.date}>
                        <span className="hide-sm">{first.date}</span>
                        {/* A phone names the year only when it is not this one. */}
                        <span className="show-sm">{fmtDay(first.date)}</span>
                      </td>
                      {line.type === "exchange" ? (
                        <>
                          <td className="num ex-cell">
                            {exchangeLabel(line.out.amount, line.out.currency, line.into.amount, line.into.currency)}
                          </td>
                          <td className="muted hide-sm">
                            {line.out.currency} → {line.into.currency}
                          </td>
                          <td className="name-cell note-wrap">
                            <span className="ccy-tag">Exchange</span> {line.out.notes}
                          </td>
                        </>
                      ) : (
                        <>
                          <td className="num" style={{ color: toneColor(line.flow.amount) }}>
                            {fmtMoney(line.flow.amount, line.flow.currency)}
                          </td>
                          <td className="muted hide-sm">{line.flow.currency}</td>
                          <td className="name-cell">
                            {tagFor(line.flow.kind) && <span className="ccy-tag">{tagFor(line.flow.kind)}</span>}{" "}
                            {/* The importer's note repeats the tag: say it once. */}
                            {line.flow.notes.trim().toLowerCase() === kindLabel(line.flow.kind).toLowerCase()
                              ? ""
                              : line.flow.notes}
                          </td>
                        </>
                      )}
                      <td className="cash-actions">
                        <div className="cash-actions-box">
                        <button
                          className="ghost"
                          title="Edit cash flow"
                          aria-label="Edit cash flow"
                          onClick={() => setEditing(first.id)}
                        >
                          <Icon name="edit" inline />
                        </button>
                        <button
                          className="danger"
                          title="Delete cash flow"
                          aria-label="Delete cash flow"
                          onClick={() => {
                            const what =
                              line.type === "exchange"
                                ? `exchange ${exchangeLabel(line.out.amount, line.out.currency, line.into.amount, line.into.currency)} (both sides)`
                                : `cash flow of ${fmtMoney(line.flow.amount, line.flow.currency)}`;
                            setFlowError(null);
                            deleteWithUndo({
                              kind: "cashflow",
                              id: first.id,
                              alsoHide: line.type === "exchange" ? [line.into.id] : undefined,
                              label: what,
                              path: `/api/cashflows/${first.id}`,
                              onSent: reloadAll,
                              onError: setFlowError,
                            });
                          }}
                        >
                          <Icon name="close" inline />
                        </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            {lines.length > RECENT_FLOWS && (
              <button
                type="button"
                className="linklike"
                style={{ fontSize: 12, marginTop: 8 }}
                onClick={() => setShowAllFlows((v) => !v)}
              >
                {showAllFlows ? "Show the latest only" : `Show all ${lines.length}`}
              </button>
            )}
          </div>
        )}
      </div>

      <ConductPanel />
    </>
  );
}

/** Planned vs actual deposit pace: the gap, what it does to the ETA, and the
 * one-off catch-up that puts the plan back on track. */
export function PlanTrackingPanel({
  pt,
  schedule,
  track,
}: {
  pt: NonNullable<GoalReport["plan_tracking"]>;
  schedule: GoalReport["schedule"];
  track: GoalReport["track"];
}) {
  const prorated = proRatedNote(schedule);
  const thisMonth = (
    <>
      {fmtMoney(pt.this_month_net)} of {fmtMoney(pt.this_month_planned)}
      {pt.this_month_remaining > 0
        ? ` · ${fmtMoney(pt.this_month_remaining)} to go`
        : " · covered ✓"}
      {prorated && <span className="muted">{prorated}</span>}
    </>
  );

  if (pt.actual_monthly == null) {
    return (
      <div className="panel mt">
        <h3>Contribution plan</h3>
        <div className="muted" style={{ fontSize: 13 }}>
          Plan: {fmtMoney(pt.planned_monthly)}/month. Not enough deposit history
          yet to judge the pace — the check starts after your first full
          calendar month. This month: {thisMonth}.
        </div>
      </div>
    );
  }

  const behind = pt.on_plan === false;
  const slip = pt.slip_months;
  // The window's comparison figure: the plan's average amount over those
  // months — the current amount unless the cadence changed inside them.
  const windowPlanned = pt.window_planned_monthly ?? pt.planned_monthly;
  const overThose = Math.abs(windowPlanned - pt.planned_monthly) >= 0.005 ? " over those months (the cadence changed)" : "";
  const month = (d: string | null | undefined) => (d ? fmtMonth(d) : "—");
  // The timeline runs at your long-run pace, whatever the last three months
  // did — the banner and the catch-up are the short-window read, the date
  // the long-run one. Since 2026-09-15 that pace is relative to the plan
  // (the schedule's amounts at your ratio to them), so a plan that steps up
  // is not judged by an average formed under a smaller cadence.
  const pace = paceLabel(pt.pace_monthly, pt.pace_ratio);
  const timeline =
    pt.eta_actual == null
      ? "no completed month to judge the pace on yet"
      : pt.eta_actual.months == null
        ? `beyond 40 years${pace}`
        : slip != null && slip > 0
          ? `${month(pt.eta_actual.date)}${pace}, ${slip} month${slip === 1 ? "" : "s"} later than planned`
          : slip != null && slip < 0
            ? `${month(pt.eta_actual.date)}${pace}, ${-slip} month${slip === -1 ? "" : "s"} earlier than planned`
            : `${month(pt.eta_planned.date)}, as planned${pace}`;
  const overall = planVerdict(track);
  // Ahead as a whole there is nothing to catch up on.
  const catchUp = behind && !overall?.ahead;
  // One verdict first: the whole plan, then what the last months did to it.
  // Behind on the deposits alone is a warning only when the plan is behind too.
  const lately = (
    <>
      <strong>{fmtMoney(pt.actual_monthly)}/month</strong> over the last {pt.window_months} months,{" "}
      {fmtMoney(windowPlanned)}/month planned{overThose}
    </>
  );

  return (
    <div className="panel mt">
      <h3>Contribution plan</h3>
      <div
        className={behind && !overall?.ahead ? "warn-note" : undefined}
        style={{ fontSize: 13, marginBottom: 12 }}
      >
        {overall && (
          <strong style={{ color: overall.ahead ? "var(--green)" : undefined }}>
            {overall.ahead ? "You are ahead of your plan" : "You are behind your plan"} by {fmtMoney(overall.by)}.{" "}
          </strong>
        )}
        {behind ? (
          <>
            {overall?.ahead ? "Only your recent deposits are lower" : "Your recent deposits are lower"} than planned:{" "}
            {lately}.
          </>
        ) : (
          <>Your deposits are on plan: {lately}.</>
        )}
      </div>
      <div className="kv-grid kv-long">
        <div className="kv">
          <div className="k">Target reached</div>
          <div className="v">{timeline}</div>
        </div>
        {catchUp && pt.shortfall != null && (
          <div className="kv">
            <div className="k">Catch-up deposit</div>
            <div className="v">{fmtMoney(pt.shortfall)}</div>
          </div>
        )}
        <div className="kv">
          <div className="k">This month</div>
          <div className="v">{thisMonth}</div>
        </div>
      </div>
      {catchUp && (
        <div className="muted" style={{ fontSize: 12, marginTop: 10 }}>
          The catch-up deposit makes up for the last {pt.window_months} months. With it, and{" "}
          {fmtMoney(pt.planned_monthly)}/month afterwards, you are back to the planned date,{" "}
          {month(pt.eta_planned.date)}.
        </div>
      )}
    </div>
  );
}

/** The plan as a whole, on the figures the Plan vs actual panel shows (the
 * broker's side only); null before the first month is over. */
export function planVerdict(track: GoalReport["track"]): { ahead: boolean; by: number } | null {
  if (!track || track.months_elapsed < 1) return null;
  const gap = track.gap - (track.outside_change ?? 0);
  return { ahead: gap >= 0, by: Math.abs(gap) };
}

/** The sentence for a target date the planned steps don't reach, "" when they
 * do or an amount gets there (2026-12-22 review: the page read "$0.00 needed"). */
export function outOfReachNote(required: GoalReport["required"]): string {
  if (required?.shortfall == null) return "";
  return (
    `With these steps you will be ${fmtMoney(required.shortfall)} short of the target in ` +
    `${fmtMonth(required.date)}: raise a planned step or pick a later date.`
  );
}

/** The first month a target date can name — next month, as YYYY-MM. */
function nextMonthISO(today = todayLocalISO()): string {
  const t = today;
  const y = Number(t.slice(0, 4));
  const m = Number(t.slice(5, 7));
  return m === 12 ? `${y + 1}-01` : `${y}-${String(m + 1).padStart(2, "0")}`;
}

/** The row in force today — the latest `from` on or before `today`; -1 with none. */
export function inForceIndex(rows: { from: string }[], today: string): number {
  let best = -1;
  rows.forEach((r, i) => {
    if (r.from && r.from <= today && (best < 0 || r.from > rows[best].from)) best = i;
  });
  return best;
}

/** The projection caption's amounts (2026-09-15): the step in force in the
 * first projected month — next month — then each later step from its day.
 * The amount in force today used to lead the sentence, so a step starting
 * tomorrow made it name a figure the curves never use. */
export function projectionCaption(
  g: Pick<GoalReport, "schedule" | "assumed_monthly_contribution" | "plan_source">,
  today = todayLocalISO(),
): string {
  const firstDay = nextMonthISO(today) + "-01";
  const steps = g.schedule ?? [];
  const begun = steps.filter((s) => s.from <= firstDay);
  const first = begun.length ? begun[begun.length - 1].monthly : g.assumed_monthly_contribution;
  const source =
    first !== g.assumed_monthly_contribution
      ? " (the plan)"
      : g.plan_source === "target_date"
        ? " (what the target date needs)"
        : g.plan_source === "observed"
          ? " (your observed pace — no plan set)"
          : " (the plan)";
  const later = steps
    .filter((s) => s.from > firstDay)
    .map((s) => `, then ${fmtMoney(s.monthly)}/month from ${fmtDayISO(s.from)}`)
    .join("");
  return `Compounding ${fmtMoney(first)}/month${source}${later}`;
}

/** 8.3 - 3 is 5.300000000000001 in floating point. */
function roundRate(pct: number): number {
  return Math.round(pct * 100) / 100;
}

/** The day before an ISO day. */
function dayBefore(iso: string): string {
  const d = new Date(iso + "T00:00:00");
  d.setDate(d.getDate() - 1);
  return todayLocalISO(d);
}

/** When a step begins inside the current month (after its first day) this
 * month's amount is pro-rated by days — said in words, or the figure reads
 * as a typo ("$262.33" is 14 days at 200, one at 420, 15 at
 * 310). The plan's start month counts whole, so its own step never counts. */
export function proRatedNote(schedule: GoalReport["schedule"], today = todayLocalISO()): string {
  const steps = schedule ?? [];
  const monthStart = today.slice(0, 7) + "-01";
  const monthEnd = today.slice(0, 7) + "-31";
  const changes = steps.filter((s, i) => i > 0 && s.from > monthStart && s.from <= monthEnd);
  if (changes.length === 0) return "";
  const before = steps[steps.indexOf(changes[0]) - 1];
  return (
    ` · pro-rated by days: ${fmtMoney(before.monthly)} until ${fmtShortDay(dayBefore(changes[0].from))}` +
    changes.map((c) => `, then ${fmtMoney(c.monthly)} from ${fmtShortDay(c.from)}`).join("")
  );
}

/** " at your pace (104% of plan)" — the ratio alone, since the plan's amounts
 * step and a single monthly figure would name today's only — or the flat
 * average when no plan month could be judged; "" without a pace. */
export function paceLabel(monthly: number | null | undefined, ratio: number | null | undefined): string {
  if (monthly == null) return "";
  return ratio != null
    ? ` at your pace (${Math.round(ratio * 100)}% of plan)`
    : ` at your average pace (${fmtMoney(monthly)}/month)`;
}

function GoalConfigForm({ goal, onSaved }: { goal: GoalReport; onSaved: () => void }) {
  const [target, setTarget] = useState(
    goal.config.target_amount != null ? String(goal.config.target_amount) : "",
  );
  // A target date (2026-09-14): the page then computes the contribution it
  // needs and tracks it as the schedule's step in force today — that step's
  // amount field yields to the date.
  const [targetDate, setTargetDate] = useState(goal.config.target_date ?? "");
  // The contribution schedule (2026-09-15): one list of steps, each amount
  // from its day until the next — the first row the day the plan runs
  // from, the row in force today marked, the rows ahead the planned
  // increases. It replaced the earlier cadences / current amount / planned
  // increases blocks, which let the current amount live for a single day
  // between an "until today" and a "from tomorrow" and could not roll once
  // an increase's day had come.
  const [rows, setRows] = useState<{ from: string; monthly: string }[]>(
    goal.config.schedule.map((s) => ({ from: s.from, monthly: String(s.monthly) })),
  );
  const [ret, setRet] = useState(String(goal.config.expected_return_pct));
  // Yearly inflation (E5): empty = off, a typed 0 is a rate.
  const [infl, setInfl] = useState(
    goal.config.inflation_pct != null ? String(goal.config.inflation_pct) : "",
  );
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inForce = inForceIndex(rows, todayLocalISO());
  const dated = !!targetDate.trim();

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    const kept = rows.filter((r) => r.from || r.monthly.trim());
    const short = kept.some((r) => !r.from || (!r.monthly.trim() && !(dated && r === rows[inForce])));
    if (short) {
      setError("Every step needs a day and an amount (0 pauses the deposits).");
      return;
    }
    setSaving(true);
    try {
      await api.updateGoal({
        // null (not undefined) so an emptied field is sent and actually cleared
        // — undefined would be dropped by JSON.stringify and silently ignored.
        target_amount: target.trim() ? Number(target) : null,
        target_date: targetDate.trim() || null,
        // Always sent: removing every row clears the plan.
        schedule: kept.map((r) => ({ from: r.from, monthly: r.monthly.trim() ? Number(r.monthly) : 0 })),
        expected_return_pct: ret.trim() ? Number(ret) : null,
        inflation_pct: infl.trim() ? Number(infl) : null,
      });
      say("Goal saved.");
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const setRow = (i: number, patch: Partial<{ from: string; monthly: string }>) =>
    setRows(rows.map((x, j) => (j === i ? { ...x, ...patch } : x)));

  return (
    <form onSubmit={submit}>
      <div className="form-row">
        <Field label={<>Target amount ({goal.base_currency})</>}>
          <input
            type="number"
            step="any"
            min="0"
            placeholder="e.g. 100000"
            value={target}
            onChange={(e) => setTarget(e.target.value)}
            style={{ width: 140 }}
          />
        </Field>
        <Field label="Target date">
          <input
            type="month"
            min={nextMonthISO()}
            placeholder="YYYY-MM"
            title="Optional: the month you want the target reached — the page then computes the monthly contribution it needs and makes it the step in force today"
            value={targetDate}
            onChange={(e) => setTargetDate(e.target.value)}
            style={{ width: 150 }}
          />
        </Field>
        <Field label="Expected return %/yr">
          <input
            type="number"
            step="any"
            min="-20"
            max="30"
            value={ret}
            onChange={(e) => setRet(e.target.value)}
            style={{ width: 120 }}
          />
        </Field>
        <Field label="Inflation %/yr (empty = off)">
          <input
            type="number"
            step="any"
            min="-5"
            max="50"
            placeholder="off"
            title="Optional. Set a yearly rate and the target is in today's money: it rises with prices, and the ETA and the required contribution are worked out against the rising target. Empty leaves every figure as it is. 0 is a rate, not off."
            value={infl}
            onChange={(e) => setInfl(e.target.value)}
            style={{ width: 130 }}
          />
        </Field>
      </div>
      <Hint label="what inflation does here" className="small">
        With a rate set, the target is in today's money. It rises every month at that rate, so the date you reach it is
        the first month your projected wealth meets the <em>rising</em> target, not today's figure. The page then also
        shows what you will need at that date, a real / nominal switch on the projection, and a required
        contribution worked out against the target after inflation. Empty keeps everything as it was; between -5 and 50
        a year.
      </Hint>
      <Field label="Contribution schedule" style={{ marginTop: 10 }}>
        {rows.map((r, i) => {
          const now = i === inForce;
          // Out of reach, the date sets no amount: the typed one counts.
          const computed = now && dated && goal.required?.shortfall == null;
          return (
            <div key={i} className="form-row" style={{ alignItems: "center", gap: 8 }}>
              <span className="muted" style={{ fontSize: 12 }}>
                from
              </span>
              <input
                type="date"
                aria-label={`Step ${i + 1} starts`}
                title="The day this amount starts — the step before runs until then; the earliest row is the day the plan runs from"
                value={r.from}
                onChange={(e) => setRow(i, { from: e.target.value })}
                style={{ width: 150 }}
              />
              <input
                type="number"
                step="any"
                min="0"
                placeholder={
                  computed
                    ? goal.required?.monthly != null
                      ? `needs ${fmtMoney(goal.required.monthly)}`
                      : "set by the target date"
                    : "amount"
                }
                disabled={computed}
                title={computed ? "Set by the target date — clear the date to type your own amount" : undefined}
                aria-label={`Step ${i + 1} monthly amount`}
                value={computed ? "" : r.monthly}
                onChange={(e) => setRow(i, { monthly: e.target.value })}
                style={{ width: 110 }}
              />
              <span className="muted" style={{ fontSize: 12 }}>
                /month
              </span>
              {now && (
                <span
                  className="badge"
                  style={{ background: "var(--accent-soft)", color: "var(--accent-2)" }}
                  title="The step in force today"
                >
                  now
                </span>
              )}
              <button type="button" className="ghost" onClick={() => setRows(rows.filter((_, j) => j !== i))}>
                Remove
              </button>
            </div>
          );
        })}
        <div>
          <button
            type="button"
            className="linklike"
            style={{ fontSize: 13 }}
            onClick={() => setRows([...rows, { from: rows.length ? "" : goal.plan_start, monthly: "" }])}
          >
            + step
          </button>
        </div>
        <div className="muted" style={{ fontSize: 12 }}>
          Each amount runs from its day until the next step. The earliest row is the day the plan runs from — your
          first deposit unless you set it — the steps behind you are what you set out to deposit then, the steps ahead
          your planned increases; the plan's path, the deposit checks, the projection and the ETA all step through
          them.
          {rows.length === 0 ? " Without a step the page projects at your observed pace." : ""}
          {dated && goal.required?.shortfall == null ? " With a target date the step in force today is what the date needs — clear the date to type your own." : ""}
        </div>
      </Field>
      {error && <ErrorNote message={error} />}
      {/* Last, under everything it saves: above the monthly amounts it read as
          done, and a change to them was lost (2026-12-24). */}
      <button type="submit" disabled={saving} style={{ marginTop: 10 }}>
        {saving ? "Saving…" : "Save goal"}
      </button>
    </form>
  );
}

function projectionOption(g: GoalReport, real = false) {
  const sym = currencySymbol();
  const fmt = (v: number | null) =>
    v == null ? "—" : sym + Number(v).toLocaleString("en-US", { maximumFractionDigits: 0 });
  // Month labels read "Apr 2049" everywhere on the page (axis, tooltip,
  // the target line's ends).
  const labels = g.projections.map((p) => fmtMonth(p.month));
  // Inflation (E5): the real view shows every figure in today's money (the
  // target is then flat); the nominal view the money of each month, so the
  // target is drawn as a rising line instead of a flat mark.
  const infl = !!g.inflation;
  const view = (key: "optimistic" | "expected" | "conservative" | "pace" | "realized") =>
    g.projections.map((p) => inView(p[key], p.deflator, infl && real));
  const risingTarget = infl && !real;
  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      backgroundColor: SURFACE_2,
      borderColor: LINE,
      textStyle: { color: INK },
      valueFormatter: fmt,
    },
    legend: { textStyle: { color: INK_MUTED }, top: 0 },
    // Headroom for a legend that wraps to two rows on a phone (four series).
    grid: { left: 80, right: 20, top: 60, bottom: 28 },
    xAxis: {
      type: "category",
      data: labels,
      axisLine: { lineStyle: { color: LINE } },
      axisLabel: X_LABEL,
    },
    yAxis: {
      type: "value",
      splitLine: { lineStyle: { color: GRID } },
      // Compact figures ("$1.8M") keep the axis narrow on a phone.
      axisLabel: { color: INK_MUTED, formatter: (v: number) => fmtCompact(v) },
    },
    series: [
      {
        name: "Optimistic",
        type: "line",
        data: view("optimistic"),
        showSymbol: false,
        lineStyle: { width: 1, type: "dashed", color: UP },
      },
      {
        name: "Expected",
        type: "line",
        data: view("expected"),
        showSymbol: false,
        lineStyle: { width: 2, color: ACCENT },
        areaStyle: { color: ACCENT_AREA },
        markLine: risingTarget ? undefined : {
          symbol: "none",
          // A yAxis-only markline gets clipped to the series' data
          // extent, so the line stopped mid-san once the Expected
          // scenario reached the target and its tail went null —
          // glaring at desktop widths. Pin both ends to the axis range,
          // and keep the label inside the plot so it can't clip at the
          // canvas edge either.
          label: { color: INK_MUTED, formatter: "Target", position: "insideEndTop" },
          lineStyle: { color: WARM, type: "dashed" },
          data: [
            [
              { xAxis: labels[0], yAxis: g.config.target_amount },
              { xAxis: labels[labels.length - 1], yAxis: g.config.target_amount },
            ],
          ],
        },
      },
      {
        name: "Conservative",
        type: "line",
        data: view("conservative"),
        showSymbol: false,
        lineStyle: { width: 1, type: "dashed", color: DOWN },
      },
      ...(risingTarget
        ? [
            {
              name: "Target (after inflation)",
              type: "line",
              data: g.projections.map((p) => p.target ?? null),
              showSymbol: false,
              lineStyle: { width: 1.5, type: "dashed", color: WARM },
            },
          ]
        : []),
      // The average pace since the first deposit, at the expected return —
      // the gap the Contribution plan describes, drawn (2026-09-14).
      ...(g.projections.some((p) => p.pace != null)
        ? [
            {
              name: "Your pace",
              type: "line",
              data: view("pace"),
              showSymbol: false,
              lineStyle: { width: 1.5, type: "dotted", color: INK_MUTED },
            },
          ]
        : []),
      // The forecast from actuals: your pace at the book's own annualized
      // return, once a year of history makes that a rate (2026-09-14).
      ...(g.projections.some((p) => p.realized != null)
        ? [
            {
              name: "Realized",
              type: "line",
              data: view("realized"),
              showSymbol: false,
              lineStyle: { width: 1.5, type: [6, 3, 2, 3], color: ACCENT_2 },
            },
          ]
        : []),
    ],
  };
}

/** "Sep 14, 2026" for an ISO day. */
function fmtDayISO(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

/** A plan's schedule in words: "$200.00/month, then $420.00/month from 1 Oct 2026". */
function describeSchedule(schedule: GoalPlan["schedule"]): string {
  return schedule
    .map((s, i) => (i === 0 ? `${fmtMoney(s.monthly)}/month` : `then ${fmtMoney(s.monthly)}/month from ${fmtDayISO(s.from)}`))
    .join(", ");
}

/** "Sep 14" for an ISO day — the track chart's axis. */
/** The track chart's axis labels (review C9): "3 Nov", plus the year when the
 * axis spans two years, so "3 Jan" cannot be this January or last. */
export function trackAxisLabel(iso: string, spansYears: boolean): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(
    undefined,
    spansYears ? { day: "numeric", month: "short", year: "numeric" } : { day: "numeric", month: "short" },
  );
}

/** Whether the dates reach into more than one calendar year. */
export function spansTwoYears(dates: string[]): boolean {
  return new Set(dates.map((d) => d.slice(0, 4))).size > 1;
}

function fmtShortDay(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/** Plan vs actual (2026-09-14): the plan as it stood when set against the
 * wealth there is — the gap split into the deposits you did or didn't make
 * and the rest, which is the market — the plan's path drawn against the
 * daily actual since the anchor, then the forecast log and the plan history. */
/** The track chart's window: the trailing period behind today and the same
 * span ahead (as far as the plan is drawn); All = everything. */
function windowTrack(points: GoalTrackResponse["points"], days: number | null) {
  if (days == null) return points;
  const back = new Date();
  back.setDate(back.getDate() - days);
  const fwd = new Date();
  fwd.setDate(fwd.getDate() + days);
  const lo = todayLocalISO(back);
  const hi = todayLocalISO(fwd) + "T23:59";
  return points.filter((p) => p.date >= lo && p.date <= hi);
}

function PlanVsActualPanel({ g, track }: { g: GoalReport; track: GoalTrackResponse | null }) {
  const plan = g.plan!;
  const t = g.track!;
  const young = t.months_elapsed < 1;
  // Outside assets moving is neither a deposit nor a return, and the plan
  // never counted them: the verdict compares the broker's side only, the
  // outside change is shown on its own line.
  const outside = t.outside_change ?? 0;
  const gap = t.gap - outside;
  const actualOwn = t.actual - outside;
  const ahead = gap >= 0;
  const signed = (v: number) => `${v >= 0 ? "+" : "−"}${fmtMoney(Math.abs(v))}`;
  const [periodDays, setPeriodDays] = useState<number | null>(null);
  const days = Math.round(t.months_elapsed * 30.44);
  return (
    <div className="panel mt">
      <div className="row-split" style={{ marginBottom: 4 }}>
        <h3 style={{ margin: 0 }}>Plan vs actual</h3>
        {track && track.points.length > 1 && <PeriodPills value={periodDays} onChange={setPeriodDays} />}
      </div>
      <div className="panel-sub">
        Plan from {fmtDayISO(plan.anchored_on)} at {fmtMoney(plan.wealth)} · {describeSchedule(plan.schedule)} at{" "}
        {plan.expected_return_pct}%
        {plan.eta_date ? ` · the plan alone, from its start, reaches ${fmtCompact(plan.target_amount)} in ${fmtMonth(plan.eta_date)}` : ""} ·
        last set {fmtDayISO(plan.set_on)}
      </div>
      {young ? (
        // Day one to day thirty: at most one month is due, so the deposit
        // and market split says little — one sentence instead.
        <div className="muted" style={{ fontSize: 13, marginBottom: 10 }}>
          {days === 0 ? "The plan starts today" : `The plan started ${days} day${days === 1 ? "" : "s"} ago`} — the
          comparison means something after the first month: each month's amount counts when you deposit it, or once
          that month is over. So far the plan expects {fmtMoney(t.planned_now)} and you have {fmtMoney(t.actual)}.
        </div>
      ) : (
        <>
          <div
            className={ahead ? undefined : "warn-note"}
            style={ahead ? { color: toneColor(1), fontSize: 13, marginBottom: 12 } : { marginBottom: 12 }}
          >
            {ahead ? "Ahead of" : "Behind"} the plan by <strong>{fmtMoney(Math.abs(gap))}</strong>
            {t.planned_now ? ` (${fmtPct((gap / t.planned_now) * 100)})` : ""} after {t.months_elapsed.toFixed(1)} months: it
            expected {fmtMoney(t.planned_now)}, you have {fmtMoney(actualOwn)}
            {Math.abs(outside) >= 0.005 ? " (holdings and cash; assets outside the broker are shown apart)" : ""}.
          </div>
          <div className="kv-grid kv-long">
            <div className="kv">
              <div className="k">Deposited since the plan's start</div>
              <div className="v">
                {fmtMoney(t.deposits_since)} · the plan assumed {fmtMoney(t.planned_deposits)} by now ·{" "}
                <span style={{ color: toneColor(t.deposit_gap) }}>{signed(t.deposit_gap)}</span>
              </div>
            </div>
            {Math.abs(t.outside_change ?? 0) >= 0.005 && (
              <div className="kv">
                <div className="k">Assets and debts outside the broker (not a deposit, not a return)</div>
                <div className="v" style={{ color: toneColor(t.outside_change) }}>
                  {signed(t.outside_change)}
                </div>
              </div>
            )}
            <div className="kv">
              <div className="k">Market moves, grants and the rest of the gap</div>
              <div className="v" style={{ color: toneColor(t.return_gap) }}>
                {signed(t.return_gap)}
              </div>
            </div>
          </div>
        </>
      )}
      {track && track.points.length > 1 && (
        <div style={{ marginTop: 10 }}>
          <Chart option={trackOption(windowTrack(track.points, periodDays))} style={{ height: 240 }} notMerge />
          <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
            Total wealth (holdings + cash{g.outside.count > 0 ? " + assets outside the broker" : ""}) over time, with the plan's path from the day it was set — drawn
            ahead as far as the plan has run (three months at least, a year at most). The line spreads each month's
            amount over its days; the figures above count it when you deposit it, or once the month is over.
          </div>
        </div>
      )}
      <EtaLogFold rows={g.eta_log} />
    </div>
  );
}

export function trackOption(points: GoalTrackResponse["points"]) {
  // A time axis: the daily actual and the monthly plan points ahead keep
  // their real spacing (a category axis squeezed a year into twelve slots
  // and the plan line looked like it shot up after today).
  const actual = points.filter((p) => p.actual != null);
  const spansYears = spansTwoYears(points.map((p) => p.date));
  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      backgroundColor: SURFACE_2,
      borderColor: LINE,
      textStyle: { color: INK },
      formatter: (ps: unknown) => {
        const arr = (Array.isArray(ps) ? ps : [ps]) as {
          axisValue: number | string;
          marker: string;
          seriesName: string;
          value: [string, number];
        }[];
        if (!arr.length) return "";
        const at = new Date(arr[0].axisValue);
        const head =
          at.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" }) +
          (at.getHours() || at.getMinutes() ? ` ${fmtTime(at)}` : "");
        return [head, ...arr.map((p) => `${p.marker} ${p.seriesName}: ${fmtMoney(p.value[1])}`)].join("<br/>");
      },
    },
    legend: { textStyle: { color: INK_MUTED }, top: 0 },
    grid: { left: 70, right: 16, top: 36, bottom: 28 },
    xAxis: {
      type: "time",
      axisLine: { lineStyle: { color: LINE } },
      axisLabel: { ...X_LABEL, formatter: (v: number) => trackAxisLabel(todayLocalISO(new Date(v)), spansYears) },
    },
    yAxis: {
      type: "value",
      scale: true,
      splitLine: { lineStyle: { color: GRID } },
      axisLabel: { color: INK_MUTED, formatter: (v: number) => fmtCompact(v) },
    },
    series: [
      {
        name: "Actual",
        type: "line",
        data: actual.map((p) => [p.date, p.actual]),
        // Dots while the series is short — on day one it is the anchor and
        // now, a line too short to see on its own.
        showSymbol: actual.length < 5,
        symbolSize: 6,
        lineStyle: { width: 2, color: ACCENT },
        areaStyle: { color: ACCENT_AREA },
      },
      {
        name: "Plan",
        type: "line",
        data: points.filter((p) => p.plan != null).map((p) => [p.date, p.plan]),
        showSymbol: false,
        lineStyle: { width: 1.5, type: "dashed", color: WARM },
      },
    ],
  };
}

/** The forecast log: one row per month as the nightly pass wrote it, and
 * the drift of the ETA once three months exist. */
export function EtaLogFold({ rows }: { rows: GoalReport["eta_log"] }) {
  if (rows.length === 0) return null;
  const drift = rows.filter((r) => r.eta_pace_months != null || r.eta_plan_months != null);
  const eta = (date: string | null, months: number | null) =>
    months == null || !date ? "beyond 40 yrs" : fmtMonth(date);
  return (
    <Fold summary={`Forecast log (${rows.length} month${rows.length === 1 ? "" : "s"})`} className="small">
      <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
        One row per month, written by the nightly pass: the wealth, the plan and your pace at the time,
        and where each said the target would land. The drift chart appears after three months.
      </div>
      {drift.length >= 3 && <Chart option={driftOption(drift)} style={{ height: 150 }} notMerge />}
      <div className="table-wrap">
        <table className="eta-log">
          <thead>
            <tr>
              <th>Month</th>
              <th className="num">Wealth</th>
              <th>Plan → ETA</th>
              <th>Pace → ETA</th>
            </tr>
          </thead>
          <tbody>
            {[...rows].reverse().map((r) => (
              <tr key={r.month}>
                <td>{fmtMonth(r.month)}</td>
                {/* In the currency of that month: the base may have been switched since. */}
                <td className="num">{fmtMoney(r.wealth, r.currency)}</td>
                <td>
                  {r.planned_monthly != null
                    ? `${fmtMoney(r.planned_monthly, r.currency)}/mo → ${eta(r.eta_plan_date, r.eta_plan_months)}`
                    : "—"}
                </td>
                <td>
                  {r.pace_monthly != null
                    ? `${fmtMoney(r.pace_monthly, r.currency)}/mo → ${eta(r.eta_pace_date, r.eta_pace_months)}`
                    : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Fold>
  );
}

function driftOption(rows: GoalReport["eta_log"]) {
  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      backgroundColor: SURFACE_2,
      borderColor: LINE,
      textStyle: { color: INK },
      valueFormatter: (v: number | null) => (v == null ? "—" : `${v} months`),
    },
    legend: { textStyle: { color: INK_MUTED }, top: 0 },
    grid: { left: 50, right: 16, top: 30, bottom: 24 },
    xAxis: {
      type: "category",
      data: rows.map((r) => fmtMonth(r.month)),
      axisLine: { lineStyle: { color: LINE } },
      axisLabel: X_LABEL,
    },
    yAxis: {
      type: "value",
      scale: true,
      splitLine: { lineStyle: { color: GRID } },
      axisLabel: { color: INK_MUTED, formatter: (v: number) => `${v} mo` },
    },
    series: [
      {
        name: "Months to target at your pace",
        type: "line",
        data: rows.map((r) => r.eta_pace_months),
        lineStyle: { width: 2, color: ACCENT },
      },
      {
        name: "At the plan",
        type: "line",
        data: rows.map((r) => r.eta_plan_months),
        lineStyle: { width: 1.5, type: "dashed", color: WARM },
      },
    ],
  };
}

/** The next round mark on the way (2026-09-14): a bar that moves within a
 * year when the target's is a sliver, dated at the plan's pace and at the
 * average pace since the first deposit. When the target itself is the next
 * mark, only the dates are added under the target bar. */
function MilestoneBlock({ ms }: { ms: NonNullable<GoalReport["milestone"]> }) {
  const when = (e: GoalEta | null | undefined) =>
    e == null ? null : e.months == null || !e.date ? "beyond 40 years" : `${fmtMonth(e.date)} (${e.months} mo)`;
  const plan = when(ms.eta_plan);
  const pace = when(ms.eta_pace);
  const dates = (
    <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
      {plan && (
        <>
          at the plan's pace by <strong>{plan}</strong>
        </>
      )}
      {plan && pace && " · "}
      {pace && (
        <>
          {paceLabel(ms.pace_monthly, ms.pace_ratio).trim() || "at your pace"} by{" "}
          <strong>{pace}</strong>
        </>
      )}
    </div>
  );
  if (ms.is_target) return dates;
  return (
    <div style={{ marginTop: 14 }}>
      <div className="row-split" style={{ marginBottom: 6 }}>
        <span style={{ fontSize: 13 }}>
          Next milestone · <strong>{fmtCompact(ms.amount)}</strong>
        </span>
        <span className="muted">{fmtPct1(ms.progress_pct)}</span>
      </div>
      <div className="bar-track" style={{ height: 10 }}>
        <div
          className="bar-fill"
          style={{
            width: `${Math.min(ms.progress_pct, 100)}%`,
            background: "var(--accent)",
          }}
        />
      </div>
      {dates}
    </div>
  );
}
