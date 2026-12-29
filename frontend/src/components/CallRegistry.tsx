import { researchPath } from "../globalSearch";
import { Fragment, useState } from "react";
import { Link } from "react-router";
import { AdviceCall, NextCash, ScorecardOverall, TodayQuote, api } from "../api/client";
import { useFetch, useReloadOn } from "../hooks/useFetch";
import useHeldHeight from "../hooks/useHeldHeight";
import Icon from "./Icons";
import { ErrorNote, Hint, Pct, Spinner } from "./ui";
import { currencySymbol, fmtNum, fmtPct, parseServerDate, todayLocalISO, toneColor } from "../format";
import { ActForm, ActMode, TradeSlotsChip, alreadyMet, orderTicket } from "./CallActions";

/* The call registry, rendered the same way wherever it appears (2026-09-06
 * review, U1/U2/M1): one row per standing call — ticker · action · size ·
 * level · act by · status · funding — at the top of the Dashboard and the
 * Advisor page (TodayPanel, fed by /api/advisor/today) and as the
 * Scorecard's Open and Resolved lists (TodayTable over the scorecard's own
 * rows — the Resolved list in `resolved` mode since 2026-09-14, where the
 * chip is what closed the call and nothing is left to act on — each
 * expanding into the full CallRow). The rows come from one backend read, so
 * no two surfaces can disagree on whether a call stands. */

export const ACTION_HINTS: Record<string, string> = {
  buy: "Initiate or add",
  trim: "Reduce but keep",
  exit: "Sell fully",
};

export const STATUS_META: Record<string, { label: string; hint: string }> = {
  followed: { label: "✓ followed", hint: "You acted on it within 14 days of the call" },
  reversed: {
    label: "↩ reversed",
    hint: "The adviser later called the other way — judged only while the call stood",
  },
  lapsed: {
    label: "lapsed",
    hint: "An entry proposal its own lens stopped repeating — three trading days passed without a re-pitch and no position was entered; judged only to the first silent report",
  },
  superseded: {
    label: "stood down",
    hint: "A later report explicitly said hold on this name — the adviser withdrew the call in words; judged only while it stood",
  },
  expired: {
    label: "expired",
    hint: "The judging window (90 days, or the call's own stated event) closed with no trade — the verdict froze there",
  },
  declined: {
    label: "declined",
    hint: "You declined this call with a reason — decided, not forgotten. It is scored on its own account to the window's end, and the adviser is told not to re-pitch it without new evidence",
  },
};

/** "6 Sep" for an ISO day — the price-basis and act-by dates on call rows. */
export function fmtDay(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
  });
}

/** "Thu 10 Sep" — the act-by day as a deadline reads. */
function fmtDeadline(iso: string): string {
  return new Date(iso + "T00:00:00").toLocaleDateString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
  });
}

/** Weekday sessions strictly after `today` up to and including `actBy`:
 * 0 when today is the last session the call can still be followed in
 * (an act-by day itself, or a weekend act-by whose last session is the
 * Friday), negative once the window has closed. */
export function sessionsLeft(actBy: string, today: string): number {
  const d = new Date(today + "T00:00:00");
  const end = new Date(actBy + "T00:00:00");
  if (end < d) return -1;
  let n = 0;
  while (d < end) {
    d.setDate(d.getDate() + 1);
    if (d.getDay() !== 0 && d.getDay() !== 6) n++;
  }
  return n;
}

/** Does the call wait for a day that is still ahead ("after the 2026-12-10
 * print")? Then it is no order yet, whatever its size says. */
export function isWaiting(call: Pick<AdviceCall, "act_from">, today: string = todayLocalISO()): boolean {
  return !!call.act_from && today < call.act_from;
}

/** The adviser's own words with the dates as the rest of the row writes them:
 * "after the Dec 10 print, only if …". */
export function adviserWords(text: string): string {
  const plain = text
    .replace(/^[\s—–-]+/, "")
    .replace(/\b\d{4}-\d{2}-\d{2}\b/g, (iso) => (isNaN(new Date(iso + "T00:00:00").getTime()) ? iso : fmtDay(iso)));
  return plain.charAt(0).toUpperCase() + plain.slice(1);
}

/** The terms worth a line: "at market" alone is what the order says already. */
function termsOf(call: AdviceCall): string {
  const terms = call.terms ?? "";
  return /^at (the )?market$/i.test(terms) ? "" : terms;
}

/** Why, and on what terms: the line under a row, so the suggestion can be
 * judged without opening the report. */
function WhyLine({ call }: { call: AdviceCall }) {
  const terms = termsOf(call);
  return (
    <div className="why-line small">
      {call.reason && (
        <span className="why">
          <strong>Why:</strong> {adviserWords(call.reason)}
        </span>
      )}
      {terms && (
        <span className="muted" title="When, on what condition and with what money, in the adviser's words">
          {adviserWords(terms)}
        </span>
      )}
    </div>
  );
}

/** The status chip of an open row: the deadline in sessions, or the
 * resting order that already answers it. */
export function openStatus(
  call: AdviceCall,
  today: string
): { text: string; tone: "open" | "urgent" | "closed" | "order"; hint: string } {
  if (call.followed === "order")
    return {
      text: "order placed",
      tone: "order",
      hint: "You have an order at your broker for this. It counts as done once it fills",
    };
  if (isWaiting(call, today) && call.waits_for)
    return {
      text: `waits for ${fmtDay(call.waits_for)}`,
      tone: "open",
      hint: "Nothing to do yet: the adviser wants to see what that day brings first",
    };
  if (!call.act_by)
    return { text: "open", tone: "open", hint: "This suggestion has no last day" };
  const left = sessionsLeft(call.act_by, today);
  if (left < 0)
    return {
      text: "too late · not done",
      tone: "closed",
      hint: "The last day passed without a trade. The suggestion stays in the record as not followed",
    };
  if (left === 0)
    return {
      text: "act today",
      tone: "urgent",
      hint: "Today is the last day a trade counts as following this suggestion",
    };
  return {
    text: `${left} trading day${left === 1 ? "" : "s"} left`,
    tone: left <= 2 ? "urgent" : "open",
    hint: "Days the market is open until the last day to follow this suggestion",
  };
}

/** The last day a call is judged on, counted the way the backend counts it
 * (_window_end): 90 days from the day it was first made, shortened — never
 * extended — by a stated event date plus the three-day reaction buffer.
 * YYYY-MM-DD, from the stamp's local day like _call_day: its UTC date is a day
 * early for a call made just after local midnight. */
export function windowEndDay(call: AdviceCall): string {
  const addDays = (iso: string, n: number) => {
    const d = new Date(iso + "T00:00:00");
    d.setDate(d.getDate() + n);
    return todayLocalISO(d);
  };
  const end = addDays(todayLocalISO(parseServerDate(call.created_at)), 90);
  const event = call.horizon_date ? addDays(call.horizon_date, 3) : null;
  return event && event < end ? event : end;
}

/** The status chip of a resolved row (the Scorecard's Resolved list, which
 * renders through the same table as the Open list since 2026-09-14): what
 * closed the call and the local day it closed on, read from the record's
 * own stamps — followed on the day you acted, stood down / reversed /
 * declined on the stamp, lapsed on its day, expired when the window shut. */
export function resolvedStatus(
  call: AdviceCall
): { text: string; tone: "open" | "done"; hint: string; day: string | null } {
  const meta = STATUS_META[call.status];
  const partly = call.status === "followed" && call.followed === "partial" ? " (partly)" : "";
  const stampDay = (iso: string | null) => (iso ? todayLocalISO(parseServerDate(iso)) : null);
  let day: string | null = null;
  switch (call.status) {
    case "followed":
      day = call.acted_on;
      break;
    case "superseded":
      day = stampDay(call.superseded_at);
      break;
    case "reversed":
      day = stampDay(call.reversed_at);
      break;
    case "lapsed":
      day = call.lapsed_on;
      break;
    case "declined":
      day = stampDay(call.declined_at);
      break;
    case "expired":
      day = windowEndDay(call);
      break;
  }
  return {
    text: meta ? `${meta.label}${partly}` : call.status,
    tone: call.status === "followed" ? "done" : "open",
    hint: meta?.hint ?? "How the call resolved",
    day,
  };
}

/* ---------- new-cash earmarking (WP6, review M7) ---------- */

/** "Next deposit: €300 still due this month of the €500 plan · €1,200
 * behind over 6 months → earmarked: CSCO ~$100 staged (by 18 Sep), then
 * NVDA ~$100" — the deposit plan tied to the buy-side calls. */
export function nextCashText(cash: NextCash, today: string = todayLocalISO()): string {
  const sym = currencySymbol(cash.currency);
  const money = (v: number) => `${sym}${Math.round(v).toLocaleString("en-US")}`;
  const head =
    cash.this_month_remaining > 0
      ? `Next deposit: ${money(cash.this_month_remaining)} still due this month of the ${money(cash.planned_monthly)} plan`
      : `Next deposit: this month's ${money(cash.planned_monthly)} is in`;
  const behind =
    cash.shortfall != null && cash.window_months > 0
      ? cash.shortfall > 0
        ? ` · ${money(cash.shortfall)} behind over ${cash.window_months} months`
        : ` · on plan over ${cash.window_months} months`
      : "";
  const marks = cash.earmarks.length
    ? " → meant for: " +
      cash.earmarks
        .map(
          (e, i) =>
            `${i ? "then " : ""}${e.ticker}${e.size_hint ? ` ${e.size_hint}` : ""}${
              e.waits_for && isWaiting({ act_from: e.act_from }, today)
                ? ` (after ${fmtDay(e.waits_for)})`
                : e.act_by
                  ? ` (by ${fmtDay(e.act_by)})`
                  : ""
            }`
        )
        .join(", ")
    : " → no suggestion to buy is waiting for it";
  return head + behind + marks;
}

/* ---------- the review desk's verdict (WP4, review U11) ---------- */

/** The latest CIO review's verdict on an open call as a badge — "✓ reviewed"
 * (agree) or "desk disputes" (dispute) — with the review's own line as
 * the hover, so the resolution reads on the row and the desk-to-desk
 * dialogue stays inside the reports. Null when the latest review predates
 * the call or did not name it. */
export function reviewBadge(
  call: AdviceCall
): { text: string; tone: "open" | "urgent"; hint: string } | null {
  if (!call.review_verdict) return null;
  const when = call.reviewed_at ? ` ${fmtStampDay(call.reviewed_at)}` : "";
  const line = call.review_verdict_text ? ` — ${call.review_verdict_text}` : "";
  if (call.review_verdict === "dispute")
    return {
      text: "review disagrees",
      tone: "urgent",
      hint: `The Risk review${when} disagrees with this suggestion; the next Moves report must answer${line}`,
    };
  return {
    text: `✓ reviewed${when}`,
    tone: "open",
    hint: `The Risk review${when} agrees with this suggestion${line}`,
  };
}

/* ---------- the investor's dispute (WP5b) ---------- */

export const DISPUTE_OUTCOME_LABELS: Record<string, string> = {
  kept: "kept",
  changed: "re-sized",
  stood_down: "stood down",
  withdrawn: "withdrawn",
};

/** "7 Sep" for a server datetime stamp. */
export function fmtStampDay(iso: string): string {
  return parseServerDate(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/** The dispute's state on a row — awaiting the next Moves report, or
 * answered by one (with what that report did to the call, read from the
 * record). Null when the call carries no dispute. A dispute is a flag,
 * never a status: the row's status chip is unchanged by it. */
export function disputeState(
  call: AdviceCall
): { text: string; answered: boolean; hint: string } | null {
  if (call.dispute_answered_at) {
    const outcome =
      DISPUTE_OUTCOME_LABELS[call.dispute_outcome ?? ""] ?? call.dispute_outcome ?? "answered";
    return {
      answered: true,
      text: `answered ${fmtStampDay(call.dispute_answered_at)} in Moves report #${call.dispute_answered_report_id}: ${outcome}`,
      hint: "The Moves report answered your dispute under its '## Investor disputes' heading; what it did with the call (kept / re-sized / stood down / withdrawn) is read from the record, not from its words",
    };
  }
  if (call.disputed_at) {
    const awaiting = call.status === "open" ? " · the next Moves report answers" : "";
    return {
      answered: false,
      text: `you disagreed on ${fmtStampDay(call.disputed_at)}: “${call.dispute}”${awaiting}`,
      hint: call.status === "open"
        ? "Your words go into the next Moves report, which must answer them. One Button writes that report"
        : "You disagreed before this was closed. Kept for the record",
    };
  }
  return null;
}

/** "You disputed 3 calls · 3 answered · the adviser changed 1" — the
 * accountability line both ways under the Scorecard tiles; null with no
 * dispute on record. */
export function disputesLine(o: ScorecardOverall): string | null {
  if (!o.disputes_raised) return null;
  return `You disagreed with ${plural(o.disputes_raised, "suggestion")} · ${o.disputes_answered} answered · the adviser changed ${o.disputes_changed}`;
}

/** The dispute's state line under a call row: the words while awaiting
 * (with a Withdraw link when the table can write), the answer paragraph
 * and a link to the report once answered. */
export function DisputeLine({ call, onChanged }: { call: AdviceCall; onChanged?: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const state = disputeState(call);
  if (!state) return null;
  return (
    <div className={`dispute-line${state.answered ? "" : " pending"}`} onClick={(e) => e.stopPropagation()}>
      <span className="state" title={state.hint}>
        {state.text}
      </span>
      {state.answered && call.dispute_answered_report_id != null && (
        <>
          {" · "}
          <Link
            to={`/advisor?report=${call.dispute_answered_report_id}`}
            className="muted"
            title="Open the report that answered"
          >
            report →
          </Link>
        </>
      )}
      {!state.answered && call.status === "open" && onChanged && (
        <>
          {" · "}
          <button
            type="button"
            className="ghost"
            disabled={busy}
            title="Take it back: the adviser is no longer asked to answer"
            onClick={async () => {
              setBusy(true);
              setError(null);
              try {
                await api.withdrawDispute(call.id);
                onChanged();
              } catch (err) {
                setError((err as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            {busy ? "Taking back…" : "Take it back"}
          </button>
        </>
      )}
      {state.answered && (
        /* The desk's paragraph folds under a tap-to-read line (2026-09-09):
           the verdict already reads on the state line, and the answer was
           taking most of a phone screen on every visit. */
        <details className="dispute-fold">
          <summary title="The adviser's answer, in its own words">the adviser's answer</summary>
          <div className="dispute-answer">
            <span className="muted small">You: “{call.dispute}”</span>
            <div style={{ marginTop: 3 }}>{call.dispute_answer}</div>
          </div>
        </details>
      )}
      {error && <ErrorNote message={error} />}
    </div>
  );
}

function levelHint(call: AdviceCall): string {
  if (call.never_offered)
    return "The share never traded at this price before the last day, so the suggestion counts neither as followed nor as ignored";
  if (call.level_offered)
    return "The share traded at this price in time";
  return "The price the adviser would act at. It has not been reached yet; an alert tells you when it is";
}

function LevelCell({ call, quote }: { call: AdviceCall; quote?: TodayQuote }) {
  if (call.level == null) return <span className="muted">—</span>;
  return (
    <div title={levelHint(call)}>
      {call.level.toLocaleString(undefined, { maximumFractionDigits: 2 })}
      {call.never_offered
        ? " · price not reached"
        : call.level_offered
          ? " ✓ reached"
          : ""}
      {quote?.price != null && quote.to_level_pct != null && (
        <div className="muted small" title="The price now, and how far it has to move to get there">
          now {fmtNum(quote.price)} ({fmtPct(quote.to_level_pct)})
        </div>
      )}
    </div>
  );
}

export function actionTone(action: string): string {
  return action === "buy" ? "bullish" : action === "exit" ? "bearish" : "neutral";
}

/* ---------- accountability (2026-09-06 review WP3: U4 / M3 / M5) ---------- */

/** The "unexecuted · cost so far" marker of an open sell-side call nobody
 * acted on: the position kept moving after the trim/exit call and nothing
 * was sold. A fall is the cost of not acting (red); a rise means not acting
 * has cost nothing so far (green). Null for every other row — the note and
 * the tiles carry the rest. */
export function costMarker(
  call: AdviceCall
): { text: string; tone: "cost" | "up"; hint: string } | null {
  if (call.outcome !== "unacted" || (call.action !== "trim" && call.action !== "exit")) return null;
  const ret = call.ret_90_pct ?? call.ret_now_pct;
  if (ret == null) return null;
  if (ret < 0)
    return {
      text: `not done · cost so far ${fmtPct(ret)}`,
      tone: "cost",
      hint: "Nothing was sold and the position kept falling after the call — what not acting has cost so far, measured from the close before the call day",
    };
  return {
    text: `not done · up ${fmtPct(ret)} since`,
    tone: "up",
    hint: "Nothing was sold and the price has risen since the call — not acting has cost nothing so far",
  };
}

/** A call's basis price with the two decimals a quote carries ("18.50",
 * "1,448.26") — fmtNum would drop a trailing zero. */
export function fmtPrice(v: number): string {
  return v.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** "from 18.50 · close 26 Aug → 4 Sep": the two closes a row's return runs
 * between — the price basis every percentage on the row shares. */
export function basisText(call: AdviceCall): string {
  if (!call.as_of) return "";
  const from = call.price_at_call != null ? `from ${fmtPrice(call.price_at_call)} · ` : "";
  const start = call.basis_date ? `close ${fmtDay(call.basis_date)} → ` : "to ";
  return `${from}${start}${fmtDay(call.as_of)}`;
}

/** The move since the call with its basis, plus the unexecuted marker —
 * the Today table's "Since call" column. */
function SinceCallCell({ call }: { call: AdviceCall }) {
  const ret = call.ret_90_pct ?? call.ret_now_pct;
  const marker = costMarker(call);
  if (ret == null)
    return (
      <span className="muted" title="No stored close after the call's basis yet">
        pending
      </span>
    );
  return (
    <div>
      <span title="The price move since the close before the call day, to the newest stored close — the same basis the scorecard judges the call on">
        <Pct value={ret} />
      </span>
      {/* The figure is the cost: the word says nothing was done about it. */}
      {marker && (
        <span className={`cost-marker ${marker.tone}`} title={marker.hint}>
          {" "}
          not done
        </span>
      )}
      <div className="muted small" title="Price basis: the close the move runs from, and the close it runs to">
        {basisText(call)}
      </div>
    </div>
  );
}

export interface AccountabilityTile {
  label: string;
  value: string;
  sub: string;
  color: string;
  hint: string;
}

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** The headline pair of the Scorecard — "acting was worth / not acting has
 * cost", each dated (since when, as of which close). The second tile's
 * label carries its sign: a positive aligned average of the unacted calls
 * means following them would have helped, i.e. not acting has COST that
 * much per call (red); negative means it has saved (green). */
export function accountabilityTiles(o: ScorecardOverall): AccountabilityTile[] {
  const asOf = o.as_of ? `as of ${fmtDay(o.as_of)}` : null;
  const acting = o.followed_avg_aligned_pct;
  const actingSub = [
    "per call",
    plural(o.followed_calls, "call") + " followed",
    o.acting_since ? `since ${fmtDay(o.acting_since)}` : null,
    asOf,
  ]
    .filter(Boolean)
    .join(" · ");
  const na = o.not_acting_avg_aligned_pct;
  const naLabel =
    na == null || na === 0 ? "Not acting" : na > 0 ? "Not acting has cost" : "Not acting has saved";
  const naSub =
    o.not_acting_calls === 0
      ? "no unexecuted call" +
        (o.never_offered_calls ? ` · ${plural(o.never_offered_calls, "untriggered anchor")} excluded` : "")
      : [
          "per call",
          plural(o.not_acting_calls, "unexecuted call"),
          o.not_acting_open_calls ? `${o.not_acting_open_calls} still open` : null,
          o.not_acting_since ? `since ${fmtDay(o.not_acting_since)}` : null,
          asOf,
          o.never_offered_calls
            ? `${plural(o.never_offered_calls, "untriggered anchor")} excluded`
            : null,
        ]
          .filter(Boolean)
          .join(" · ");
  const tiles: AccountabilityTile[] = [
    {
      label: "Acting was worth",
      value: fmtPct(acting),
      sub: actingSub,
      color: toneColor(acting),
      hint: "The average move of the calls you followed, with the call's direction folded in (an avoided fall counts positive), from the close before each call to the newest stored close",
    },
    {
      label: naLabel,
      value: na == null ? "—" : `${Math.abs(na).toFixed(2)}%`,
      sub: naSub,
      color: na == null || na === 0 ? "var(--muted)" : na > 0 ? "var(--red)" : "var(--green)",
      hint: "Every call nobody acted on whose setup triggered — still inside its window, window closed or expired — averaged the same way: what following them would have been worth so far. A level-anchored call whose anchor never printed is left out (the setup didn't fire), as are calls the adviser itself withdrew",
    },
  ];
  // The calls you declined, on their own account (WP5): a decision, not an
  // omission — shown only once there is one.
  if (o.declined_calls > 0) {
    const dc = o.declined_avg_aligned_pct;
    tiles.push({
      label: dc == null || dc === 0 ? "Declining" : dc > 0 ? "Declining has cost" : "Declining has saved",
      value: dc == null ? "—" : `${Math.abs(dc).toFixed(2)}%`,
      sub: [
        "per call",
        plural(o.declined_calls, "declined call"),
        o.declined_since ? `since ${fmtDay(o.declined_since)}` : null,
        asOf,
      ]
        .filter(Boolean)
        .join(" · "),
      color: dc == null || dc === 0 ? "var(--muted)" : dc > 0 ? "var(--red)" : "var(--green)",
      hint: "The calls you declined with a reason, averaged the same way to the window's end: what following them would have been worth. Positive means declining has cost that much per call so far",
    });
  }
  return tiles;
}

/** The sample-size caveat under the tiles: sixteen scored calls over five
 * weeks is a tendency, not a verdict (review U4). */
export function sampleCaveat(o: ScorecardOverall, today: string = todayLocalISO()): string | null {
  if (!o.record_since || o.calls === 0) return null;
  const days = Math.max(
    1,
    Math.round(
      (new Date(today + "T00:00:00").getTime() -
        new Date(o.record_since + "T00:00:00").getTime()) /
        86_400_000
    )
  );
  if (o.calls >= 30 && days >= 90) return null;
  return `${plural(o.calls, "call")} over ${plural(days, "day")} since ${fmtDay(o.record_since)} — a thin sample: read the pair as a tendency, not a verdict.`;
}

/** The answers a call takes, and what each does. */
const ANSWER: Record<ActMode, { label: string; hint: string }> = {
  placed: { label: "Order placed", hint: "You gave your broker the order; it has not gone through yet" },
  filled: { label: "Filled", hint: "The trade is done: record it" },
  declined: {
    label: "Declined",
    hint: "You pass, with a reason. It leaves this list and the adviser stops repeating it",
  },
  disputed: {
    label: "Disagree",
    hint: "Say why, and the next Moves report must answer. The suggestion stays open",
  },
};

/** Which answers are open on a call, the likeliest first: one with an order
 * resting is only waiting for its fill; one dispute at a time. */
export function answerModes(call: AdviceCall): ActMode[] {
  const dispute = disputeState(call);
  const modes: ActMode[] = call.followed === "order" ? ["filled"] : ["placed", "filled", "declined"];
  return dispute != null && !dispute.answered ? modes : [...modes, "disputed"];
}

/** The registry as a table — desktop shows every column, a phone folds
 * size, level and funding into the ticker cell. `expandable` rows open
 * into the full CallRow (the Scorecard's Open list). */
export function TodayTable({
  calls,
  quotes = {},
  today = todayLocalISO(),
  expandable = false,
  resolved = false,
  onChanged,
}: {
  calls: AdviceCall[];
  quotes?: Record<string, TodayQuote>;
  today?: string;
  expandable?: boolean;
  /** The Scorecard's Resolved list: the chip is what closed the call and the
   * day it did, the act-by column becomes that day, and there is no ticket
   * and no buttons — onChanged then only serves the expanded record
   * (Reconsider on a declined call, the dispute line). */
  resolved?: boolean;
  /** Fires after a Placed / Filled / Declined write so the registry
   * refetches; without it the rows render read-only. */
  onChanged?: () => void;
}) {
  const [open, setOpen] = useState<number | null>(null);
  // One inline act form at a time: which call, and what for.
  const [acting, setActing] = useState<{ id: number; mode: ActMode } | null>(null);
  const canAct = !!onChanged && !resolved;
  // Most calls name no source of money: the column shows when one does.
  const funded = calls.some((c) => c.funding);
  const columns = 7 + (funded ? 1 : 0) + (canAct ? 1 : 0);
  return (
    <div className="table-wrap">
      <table className="today-table">
        <thead>
          <tr>
            <th>Ticker</th>
            <th>Action</th>
            <th className="hide-sm">How much</th>
            <th className="hide-sm">At price</th>
            <th className="hide-sm">Price since</th>
            <th className="hide-sm">{resolved ? "Closed" : "Last day"}</th>
            <th>Status</th>
            {funded && <th className="hide-sm">Funding</th>}
            {canAct && (
              <th className="hide-sm" title="The order to give your broker, and your answer">
                Order
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {calls.map((c) => {
            const done = resolved ? resolvedStatus(c) : null;
            const status = done ?? openStatus(c, today);
            const quote = quotes[c.ticker];
            const expanded = expandable && open === c.id;
            const marker = costMarker(c);
            const move = c.ret_90_pct ?? c.ret_now_pct;
            const form = acting?.id === c.id ? acting.mode : null;
            const met = resolved ? null : alreadyMet(c, quote);
            const waiting = !resolved && isWaiting(c, today);
            const why = !resolved && !expanded && !!(c.reason || termsOf(c));
            const ticket = canAct && !met && !waiting ? orderTicket(c, quote) : null;
            const dispute = disputeState(c);
            const badge = reviewBadge(c);
            // The order the broker would take, and one button for the answer:
            // which one (placed, filled, declined, dispute) is picked in the
            // form it opens (2026-12-24: four buttons a row were most of the
            // table). In the Act column on desktop, under the status on a phone.
            const modes = canAct ? answerModes(c) : [];
            const ticketLine = ticket ? (
              <span className="ticket small" title={ticket.hint || "The order to give your broker"}>
                {c.conditional ? `if the condition holds: ${ticket.text}` : ticket.text}
              </span>
            ) : waiting ? (
              // One already placed says so in its status.
              c.followed === "order" ? null : <span className="ticket small muted">no order yet</span>
            ) : met ? (
              <span className="ticket small muted">nothing to do</span>
            ) : null;
            const answer = canAct ? (
              <button
                type="button"
                className={`ghost answer${form ? " active" : ""}`}
                aria-expanded={form !== null}
                title="Record the order you placed, the trade you made, or why you passed or disagree"
                onClick={() => setActing(form ? null : { id: c.id, mode: met && modes.includes("declined") ? "declined" : modes[0] })}
              >
                Answer
              </button>
            ) : null;
            return (
              <Fragment key={c.id}>
                <tr
                  className={[expandable && "clickable", why && "has-why"].filter(Boolean).join(" ") || undefined}
                  title={expandable ? "Show the call's full record" : undefined}
                  onClick={expandable ? () => setOpen(expanded ? null : c.id) : undefined}
                >
                  <td className="ticker-cell">
                    <Link
                      to={researchPath(c.ticker)}
                      onClick={(e) => e.stopPropagation()}
                      title="Open research"
                    >
                      {c.ticker}
                    </Link>
                    {c.name && (
                      <div className="name muted small" title={c.name}>
                        {c.name}
                      </div>
                    )}
                    <div className="show-sm small">
                      {[
                        c.size_hint || null,
                        c.level != null
                          ? `at ${c.level.toLocaleString(undefined, { maximumFractionDigits: 2 })}`
                          : null,
                        c.funding ? `from ${c.funding}` : null,
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </div>
                    {/* The phone folds the since-call move and the marker here too. */}
                    {move != null && (
                      <div className="show-sm small" style={{ marginTop: 2 }}>
                        <Pct value={move} />
                        <span className="muted"> {basisText(c)}</span>
                        {marker && (
                          <span className={`cost-marker ${marker.tone}`} title={marker.hint}>
                            {" "}
                            not done
                          </span>
                        )}
                      </div>
                    )}
                  </td>
                  <td className="action-cell">
                    <span className={`badge ${actionTone(c.action)}`} title={ACTION_HINTS[c.action] ?? ""}>
                      {c.action}
                    </span>
                  </td>
                  <td className="hide-sm">{c.size_hint || <span className="muted">—</span>}</td>
                  <td className="hide-sm">
                    <LevelCell call={c} quote={quote} />
                  </td>
                  <td className="hide-sm since">
                    <SinceCallCell call={c} />
                  </td>
                  <td className="hide-sm act-by">
                    {done ? (
                      done.day ? (
                        <span title="The day the call closed, from the record's own stamps">{fmtDeadline(done.day)}</span>
                      ) : (
                        <span className="muted">—</span>
                      )
                    ) : c.act_by ? (
                      <span
                        title={
                          waiting
                            ? "The last day a trade counts as following this: 14 days after the day it waits for"
                            : "The last day a trade counts as following this: 14 days after the adviser last repeated it"
                        }
                      >
                        {fmtDeadline(c.act_by)}
                      </span>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td className="status-cell">
                    {/* Chip, verdict badge and (on a phone) the act-by day: a
                        column on desktop, one wrapping row on a phone. */}
                    <div className="status-stack">
                      {/* A call that is met has no deadline left to count. */}
                      <span className={`today-status ${met ? "done" : status.tone}`} title={met?.hint ?? status.hint}>
                        {met?.text ?? status.text}
                      </span>
                      {badge && (
                        <span className={`today-status ${badge.tone} review-badge`} title={badge.hint}>
                          {badge.text}
                        </span>
                      )}
                      {done
                        ? done.day && <span className="show-sm small muted">on {fmtDeadline(done.day)}</span>
                        : c.act_by && <span className="show-sm small muted">by {fmtDeadline(c.act_by)}</span>}
                    </div>
                    {/* The ticket and the button sit in their own column on desktop and
                        fold under the chips on a phone. */}
                    {answer && (
                      <div className="show-sm act-fold" onClick={(e) => e.stopPropagation()}>
                        <div className="act-line">
                          {ticketLine}
                          {answer}
                        </div>
                      </div>
                    )}
                  </td>
                  {funded && <td className="hide-sm muted">{c.funding ? `from ${c.funding}` : "—"}</td>}
                  {answer && (
                    <td className="hide-sm act-cell" onClick={(e) => e.stopPropagation()}>
                      <div className="act-line">
                        {ticketLine}
                        {answer}
                      </div>
                    </td>
                  )}
                </tr>
                {why && (
                  <tr className="detail why-row">
                    <td colSpan={columns}>
                      <WhyLine call={c} />
                    </td>
                  </tr>
                )}
                {form && onChanged && (
                  <tr className="detail act-row">
                    <td colSpan={columns}>
                      <div className="act-modes" role="group" aria-label={`Your answer on ${c.ticker}`}>
                        {modes.map((m) => (
                          <button
                            key={m}
                            type="button"
                            className={"ghost" + (m === form ? " active" : "")}
                            aria-pressed={m === form}
                            title={ANSWER[m].hint}
                            onClick={() => setActing({ id: c.id, mode: m })}
                          >
                            {ANSWER[m].label}
                          </button>
                        ))}
                      </div>
                      <ActForm
                        call={c}
                        quote={quote}
                        mode={form}
                        onDone={() => {
                          setActing(null);
                          onChanged();
                        }}
                        onCancel={() => setActing(null)}
                      />
                    </td>
                  </tr>
                )}
                {dispute && !expanded && (
                  <tr className="detail dispute-row">
                    <td colSpan={columns}>
                      <DisputeLine call={c} onChanged={onChanged} />
                    </td>
                  </tr>
                )}
                {expanded && (
                  <tr className="detail">
                    <td colSpan={columns}>
                      <CallRow call={c} onChanged={onChanged} />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

/** The registry's compact face — the Dashboard's recap (2026-09-09): one
 * chip per standing call, most urgent first — ticker · action · status —
 * each opening the Advisor page, where the full table with its tickets,
 * buttons and next-deposit line lives. Reads only; nothing to act on here. */
export function TodayRecap({
  calls,
  quotes = {},
  today = todayLocalISO(),
}: {
  calls: AdviceCall[];
  quotes?: Record<string, TodayQuote>;
  today?: string;
}) {
  return (
    <div className="today-recap">
      {calls.map((c) => {
        const met = alreadyMet(c, quotes[c.ticker]);
        const status = met ? { text: met.text, tone: "done" } : openStatus(c, today);
        const hint = [
          c.name,
          ACTION_HINTS[c.action] ?? c.action,
          c.size_hint || null,
          c.act_by ? `act by ${fmtDeadline(c.act_by)}` : null,
        ]
          .filter(Boolean)
          .join(" · ");
        return (
          <Link
            key={c.id}
            to="/advisor"
            className="today-recap-chip"
            title={`${hint} — open the Adviser page to answer`}
          >
            <strong>{c.ticker}</strong>
            <span className={`action ${actionTone(c.action)}`}>{c.action}</span>
            <span className="size">{c.size_hint}</span>
            <span className={`state ${status.tone}`}>{status.text}</span>
          </Link>
        );
      })}
    </div>
  );
}

/** The registry's live face — fetched from /api/advisor/today. Hidden
 * entirely on a fresh install (`hideWhenEmpty` and no record at all);
 * otherwise an empty book says so in one line. `compact` renders the
 * recap chips instead of the table (the Dashboard). */
export function TodayPanel({
  hideWhenEmpty = false,
  linkToAdvisor = false,
  compact = false,
  version = 0,
  onChanged,
}: {
  hideWhenEmpty?: boolean;
  linkToAdvisor?: boolean;
  compact?: boolean;
  version?: number;
  /** Called after a Placed / Filled / Declined write (the panel reloads
   * itself either way; the page may bump other panels). */
  onChanged?: () => void;
}) {
  const today = useFetch(() => api.advisorToday(), []);
  useReloadOn(version, today.reload);
  const data = today.data;
  const box = useHeldHeight<HTMLDivElement>(compact ? "today" : "today-table", data != null || today.error != null);
  const changed = () => {
    today.reload();
    onChanged?.();
  };
  if (!data) {
    // Nothing recorded last time: no box to keep.
    if (hideWhenEmpty && (box.held === 0 || today.error)) return null;
    return (
      <div className={`panel today-panel${compact ? " compact" : ""}`} style={box.style}>
        {compact && <h3>Today</h3>}
        {today.error ? <ErrorNote message={today.error} /> : <Spinner label="Loading suggestions…" />}
      </div>
    );
  }
  if (data.calls.length === 0 && hideWhenEmpty && data.calls_total === 0) return null;
  const n = data.calls.length;
  // One heading system (2026-09-09 review F3) and, on the compact face, no
  // trade-slot chip (F2 — it belongs with the tickets on the Advisor page)
  // and the Advisor link inline (F13).
  return (
    <div className={`panel today-panel${compact ? " compact" : ""}`} ref={box.ref}>
      <div className="row-split">
        <h3>Today</h3>
        {!compact && (
          <div className="row-actions">
            <TradeSlotsChip slots={data.trade_slots} />
          </div>
        )}
      </div>
      <div className="panel-sub">
        {n === 0 ? "No open suggestions" : `${n} open suggestion${n === 1 ? "" : "s"} from the adviser, most urgent first`}
        {linkToAdvisor && (
          <>
            {" · "}
            <Link to="/advisor" title="The full list, where you can answer">
              Adviser →
            </Link>
          </>
        )}
      </div>
      {n === 0 ? (
        <div className="muted" style={{ fontSize: 13, marginTop: 8 }}>
          Nothing to do now. New suggestions come with the next report.
          {data.remaining_unextracted > 0 &&
            ` ${data.remaining_unextracted} older report${data.remaining_unextracted === 1 ? "" : "s"} can still be read for suggestions on the Adviser page.`}
        </div>
      ) : compact ? (
        <TodayRecap calls={data.calls} quotes={data.quotes} />
      ) : (
        <>
          <div style={{ marginTop: 8 }}>
            <TodayTable calls={data.calls} quotes={data.quotes} onChanged={changed} />
          </div>
          {data.next_cash && (
            <div
              className="next-cash muted"
              title="Your monthly plan from the Goal page, and the suggested purchases it could pay for, most urgent first"
            >
              {nextCashText(data.next_cash)}
            </div>
          )}
          <Hint label="what the words mean">
            Each row is something the adviser suggests. "At price" is the price it would act at.
            "Price since" is how far the share has moved since the suggestion. "Last day" is the last
            day a trade counts as following it. One that "waits for" a day is no order yet: the adviser
            wants to see that day's news first. With Answer you say what you did: Order placed, Filled
            (the trade is done), Declined (you pass, with a reason; it leaves this list) or Disagree
            (it stays, and the next Moves report must answer you). Prices are the latest the app has{data.as_of ? `; returns as of the ${fmtDay(data.as_of)} close.` : "."}
          </Hint>
        </>
      )}
    </div>
  );
}

/** One call's full record — the Scorecard's row (open rows expand into it
 * from the registry table; resolved rows list it directly). */
export function CallRow({ call, onChanged }: { call: AdviceCall; onChanged?: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ret = call.ret_90_pct ?? call.ret_now_pct;
  const status = STATUS_META[call.status];
  const daysLeft = Math.max(
    0,
    Math.ceil((new Date(windowEndDay(call) + "T00:00:00").getTime() - Date.now()) / 86_400_000)
  );
  return (
    <div style={{ padding: "8px 0", borderTop: "1px solid var(--border, #333)" }}>
      <div className="row-split">
        <div>
          <strong>{call.ticker}</strong>{" "}
          {call.name && (
            // The misread guard (look-alike tickers): the company name rides beside
            // the ticker, truncated so long names keep the row one line at
            // phone width.
            <span
              className="muted"
              style={{
                fontSize: 12,
                display: "inline-block",
                maxWidth: 140,
                overflow: "hidden",
                textOverflow: "ellipsis",
                whiteSpace: "nowrap",
                verticalAlign: "bottom",
              }}
              title={call.name}
            >
              {call.name}
            </span>
          )}{" "}
          <span className="badge" title={ACTION_HINTS[call.action] ?? ""}>
            {call.action}
          </span>
          {call.size_hint && (
            <span className="muted" style={{ fontSize: 12 }}>
              {" "}
              {call.size_hint}
            </span>
          )}
          {call.funding && (
            <span className="muted" style={{ fontSize: 12 }} title="How the call says it is paid for, in its own words">
              {" "}
              · from {call.funding}
            </span>
          )}
        </div>
        <div style={{ fontSize: 13, whiteSpace: "nowrap" }}>
          {ret == null ? (
            <span className="muted" title="No close after the call yet">
              pending
            </span>
          ) : (
            <>
              <Pct value={ret} />
              {call.as_of && (
                <span
                  className="muted"
                  style={{ fontSize: 11 }}
                  title="The stored close this return runs to"
                >
                  {" "}
                  as of {fmtDay(call.as_of)}
                </span>
              )}
              {call.hit != null && (
                <span title="The adviser's direction call: ✓ = the price went the way it said (a fall after a trim/exit is a hit). This grades the adviser — whether YOU acted, and what that was worth, is the line below the row">
                  {" "}
                  <Icon name={call.hit ? "check" : "close"} inline />
                </span>
              )}
              {(call.excess_90_pct ?? call.excess_now_pct) != null && (
                <span
                  className="muted"
                  style={{ fontSize: 11 }}
                  title="The same move minus the benchmark's — did the call beat just holding the market?"
                >
                  {" "}
                  ({fmtPct((call.excess_90_pct ?? call.excess_now_pct)!)} vs mkt)
                </span>
              )}
            </>
          )}
        </div>
      </div>
      <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
        {fmtStampDay(call.created_at)}
        {call.price_at_call != null && (
          <span title="The last stored close before the call's day — the price the return is measured from">
            {" "}
            · from {fmtPrice(call.price_at_call)} {call.currency}
            {call.basis_date ? ` (close ${fmtDay(call.basis_date)})` : ""}
          </span>
        )}
        {call.times_affirmed > 1 && (
          <>
            {" "}
            · affirmed ×{call.times_affirmed}
            {call.last_affirmed_at && (
              <span title="The most recent report that re-stated this call">
                {" "}
                · last {fmtStampDay(call.last_affirmed_at)}
              </span>
            )}
          </>
        )}
        {call.horizon_date && (
          <>
            {" · "}
            <span title="The call ties itself to this event date — it is judged to the event (+3d), and acting after it doesn't count as following">
              until {fmtDay(call.horizon_date)}
            </span>
          </>
        )}
        {call.level != null && (
          <>
            {" · "}
            <span title={levelHint(call)}>
              at{" "}
              {call.level.toLocaleString(undefined, {
                maximumFractionDigits: 2,
              })}
              {call.never_offered
                ? " · never offered"
                : call.level_offered
                  ? " ✓ offered"
                  : " · not offered yet"}
            </span>
          </>
        )}
        {" · "}
        {status ? (
          <span title={status.hint}>
            {status.label}
            {call.status === "followed" && call.followed === "partial" && " (partly)"}
          </span>
        ) : (
          <span title="No matching trade yet — act by the date shown to count as following (14 days from the latest affirmation, never past a stated event); the verdict freezes when the judging window ends">
            open · act by {call.act_by ? fmtDay(call.act_by) : "—"} · verdict freezes in{" "}
            {daysLeft}d
          </span>
        )}
        {call.followed === "order" && (
          <span title="A resting broker order stands behind this call — counted as acting, judged once it fills or is cancelled">
            {" "}
            · order resting
          </span>
        )}
        {(() => {
          const badge = reviewBadge(call);
          return badge ? (
            <span title={badge.hint}>
              {" · "}
              {badge.text}
            </span>
          ) : null;
        })()}
      </div>
      {(call.note || costMarker(call)) && (
        <div
          className="call-note muted"
          style={{ fontSize: 12, marginTop: 3 }}
          title="How the call stands or resolved and what that was worth to you, in its own numbers — from the trade log and the stored closes, dated"
        >
          {(() => {
            const marker = costMarker(call);
            return marker ? (
              <span className={`cost-marker ${marker.tone}`} title={marker.hint} style={{ marginRight: 6 }}>
                {marker.text}
              </span>
            ) : null;
          })()}
          {call.note}
        </div>
      )}
      {call.rationale && (
        <div className="muted" style={{ fontSize: 12, marginTop: 2, fontStyle: "italic" }}>
          {call.rationale}
        </div>
      )}
      <DisputeLine call={call} onChanged={onChanged} />
      {call.status === "declined" && onChanged && (
        <div style={{ marginTop: 6 }}>
          <button
            type="button"
            className="ghost"
            disabled={busy}
            title="Undo the decline — the call stands again in the Today table and the adviser may restate it"
            onClick={async (e) => {
              e.stopPropagation();
              setBusy(true);
              setError(null);
              try {
                await api.reconsiderCall(call.id);
                onChanged();
              } catch (err) {
                setError((err as Error).message);
              } finally {
                setBusy(false);
              }
            }}
          >
            {busy ? "Reopening…" : "Reconsider"}
          </button>
          {error && <ErrorNote message={error} />}
        </div>
      )}
    </div>
  );
}
