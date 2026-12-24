import { newsPath } from "../globalSearch";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, CalendarEvent, EarningsEventDetail } from "../api/client";
import { useFetch } from "../hooks/useFetch";
import { PageHead, ErrorNote, Spinner } from "../components/ui";
import MarkdownLite from "../components/MarkdownLite";
import {
  addMonths,
  byDay,
  comingDays,
  dayWords,
  isWeekend,
  monthOf,
  monthWeeks,
  shortLabel,
} from "../calendarGrid";
import { fmtPct1, todayLocalISO } from "../format";
import { macroTableNeedsUpdate } from "../txRules";

/* The Calendar tab: a month at a time (2026-12-24; an agenda before), two
 * months back and two ahead — market events on the names you track (earnings
 * from the Alpha Vantage cache, best-effort dividend dates, official macro
 * release dates) with the advisor's standing calls, one per call on its
 * act-by day or on the day it resolved, in the scorecard's own state
 * (2026-09-06 review, U8). Beside the grid (under it on a phone) stand the
 * picked day's events in full, or what comes next; a past earnings row taps
 * open into a card with the stored call transcript's summary. */

const FILTERS: { key: string; label: string }[] = [
  { key: "all", label: "All" },
  { key: "earnings", label: "Earnings" },
  { key: "dividend", label: "Dividends" },
  { key: "macro", label: "Macro" },
  { key: "advisor", label: "Advisor" },
];

const KIND_HINT: Record<string, string> = {
  earnings: "Scheduled report date (Alpha Vantage calendar; US listings)",
  dividend: "From Yahoo's dividend fields — best-effort, so it carries an est. tag",
  macro: "Official release schedule (BLS / Federal Reserve), maintained in the app",
  advisor:
    "A standing call from the scorecard, on the last day a trade still counts as following it — or on the day it resolved, with the outcome. Tap to open the Advisor",
};

/** Events a day's cell spells out; the rest are counted. */
const CELL_EVENTS = 3;
/** Events the "Coming up" list shows, about the height of the grid. */
const COMING_EVENTS = 8;

type DetailState = EarningsEventDetail | "loading" | "error";

function EventDetailCard({ detail }: { detail: DetailState | undefined }) {
  if (detail === undefined || detail === "loading")
    return <div className="cal-detail muted">Loading…</div>;
  if (detail === "error")
    return <div className="cal-detail muted">Couldn't load the summary — try again.</div>;
  if (!detail.has_transcript)
    return (
      <div className="cal-detail muted">
        No call transcript stored for this print — transcripts are captured
        automatically for prints from Aug 2026 onward.
      </div>
    );
  if (!detail.summary)
    return (
      <div className="cal-detail muted">
        Transcript stored — its summary lands on the next maintenance pass
        (≤15 min).
      </div>
    );
  return (
    <div className="cal-detail">
      <MarkdownLite text={detail.summary} />
      <div className="cal-detail-foot">
        {detail.quarter} earnings call ·{" "}
        <Link to={newsPath(detail.ticker)}>full transcript in News →</Link>
      </div>
    </div>
  );
}

export default function CalendarPage() {
  const navigate = useNavigate();
  const feed = useFetch(() => api.calendar(), []);
  const holdings = useFetch(() => api.holdings(), []);
  // Only for macro_calendar_ends: a failed read just hides the notice.
  const status = useFetch(() => api.dataStatus(), []);
  const settings = useFetch(() => api.settings(), []);
  const [filter, setFilter] = useState("all");
  // The month on show and the picked day; null = this month, nothing picked.
  const [monthPick, setMonth] = useState<string | null>(null);
  const [picked, setPicked] = useState<string | null>(null);
  // One card open at a time; details cached per "date:ticker" key.
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [details, setDetails] = useState<Record<string, DetailState>>({});

  const weights = useMemo(() => {
    const m = new Map<string, number>();
    for (const h of holdings.data ?? [])
      if (h.weight_pct != null) m.set(h.ticker.toUpperCase(), h.weight_pct);
    return m;
  }, [holdings.data]);

  // The server's calendar day decides past vs upcoming, so the split can't
  // disagree with the feed around midnight.
  const today = feed.data?.today ?? todayLocalISO();

  const days = useMemo(
    () => byDay((feed.data?.events ?? []).filter((e) => filter === "all" || e.kind === filter)),
    [feed.data, filter],
  );
  const month = monthPick ?? monthOf(today);
  const weeks = useMemo(() => monthWeeks(month), [month]);
  const firstMonth = monthOf(feed.data?.start ?? today);
  const lastMonth = monthOf(feed.data?.end ?? today);
  const coming = comingDays(days, today, COMING_EVENTS);

  const show = (m: string | null) => {
    setMonth(m);
    setPicked(null);
    setOpenKey(null);
  };
  const pick = (day: string) => {
    setPicked((p) => (p === day ? null : day));
    setOpenKey(null);
    // A day of the month before or after, from the first or last week.
    if (monthOf(day) !== month && monthOf(day) >= firstMonth && monthOf(day) <= lastMonth)
      setMonth(monthOf(day));
  };

  const toggleDetail = (e: CalendarEvent) => {
    const key = `${e.date}:${e.ticker}`;
    if (openKey === key) {
      setOpenKey(null);
      return;
    }
    setOpenKey(key);
    const cached = details[key];
    if (cached === undefined || cached === "error") {
      setDetails((d) => ({ ...d, [key]: "loading" }));
      api.calendarEarningsDetail(e.ticker!, e.date).then(
        (det) => setDetails((d) => ({ ...d, [key]: det })),
        () => setDetails((d) => ({ ...d, [key]: "error" }))
      );
    }
  };

  const renderEvents = (iso: string) => (
    <div className="cal-events">
      {(days.get(iso) ?? []).map((e, j) => {
        // A PAST earnings print opens the stored call transcript's
        // summary card; an advisor row opens the Advisor page, whose
        // Today table carries the call.
        const earningsTap = iso < today && e.kind === "earnings" && !!e.ticker;
        const advisorTap = e.kind === "advisor";
        const tappable = earningsTap || advisorTap;
        const key = `${e.date}:${e.ticker}`;
        const open = earningsTap && openKey === key;
        const act = () => (earningsTap ? toggleDetail(e) : navigate("/advisor"));
        return (
          <div key={j}>
            <div
              className={
                `cal-ev ${e.kind}` +
                (e.kind === "advisor" && e.status ? ` st-${e.status}` : "") +
                (tappable ? " tap" : "")
              }
              title={
                earningsTap
                  ? "Tap for the earnings-call summary"
                  : KIND_HINT[e.kind] ?? ""
              }
              {...(tappable
                ? {
                    role: "button",
                    tabIndex: 0,
                    onClick: act,
                    onKeyDown: (ev: React.KeyboardEvent) => {
                      if (ev.key === "Enter" || ev.key === " ") {
                        ev.preventDefault();
                        act();
                      }
                    },
                  }
                : {})}
            >
              <span className="t">
                {e.ticker ? <b>{e.ticker}</b> : null}
                {e.ticker
                  ? " " + e.label.slice(e.ticker.length).trim()
                  : e.label}
                {e.held && weights.has(e.ticker ?? "") && (
                  <span className="cal-held">HELD {fmtPct1(weights.get(e.ticker!)!)}</span>
                )}
                {e.held && !weights.has(e.ticker ?? "") && (
                  <span className="cal-held">HELD</span>
                )}
                {e.est && <span className="muted"> est.</span>}
              </span>
              <span className="cal-tag">
                {e.kind === "advisor" && e.status
                  ? e.status.replace("_", " ")
                  : e.kind}
              </span>
              {earningsTap && (
                <span className="cal-chev">{open ? "▾" : "▸"}</span>
              )}
            </div>
            {open && <EventDetailCard detail={details[key]} />}
          </div>
        );
      })}
    </div>
  );

  if (feed.loading) return <Spinner label="Loading calendar…" />;

  return (
    <>
      <PageHead title="Calendar" at={feed.updatedAt} />

      {feed.error && <ErrorNote message={feed.error} />}

      {macroTableNeedsUpdate(status.data?.macro_calendar_ends, today) && (
        <p className="muted" style={{ fontSize: 12 }}>
          Macro dates end on {status.data?.macro_calendar_ends}: the yearly table needs its
          update.
        </p>
      )}

      <div className="cal-filters">
        {FILTERS.map((f) => (
          <button
            key={f.key}
            type="button"
            className={"cal-chip" + (filter === f.key ? " on" : "")}
            aria-pressed={filter === f.key}
            onClick={() => setFilter(f.key)}
          >
            {f.key !== "all" && <span className={`cal-dot ${f.key}`} />}
            {f.label}
          </button>
        ))}
      </div>

      <div className="cal-cols">
        <section className="panel cal-month" aria-label={dayWords(`${month}-01`, { month: "long", year: "numeric" })}>
          <div className="cal-head">
            <h2>{dayWords(`${month}-01`, { month: "long", year: "numeric" })}</h2>
            <div className="cal-nav">
              {month !== monthOf(today) && (
                <button type="button" className="ghost" onClick={() => show(null)}>
                  Today
                </button>
              )}
              <button
                type="button"
                className="ghost"
                aria-label="Previous month"
                disabled={month <= firstMonth}
                onClick={() => show(addMonths(month, -1))}
              >
                ‹
              </button>
              <button
                type="button"
                className="ghost"
                aria-label="Next month"
                disabled={month >= lastMonth}
                onClick={() => show(addMonths(month, 1))}
              >
                ›
              </button>
            </div>
          </div>
          <div className="cal-grid">
            {weeks[0].map((d) => (
              <div key={d} className="cal-dow" aria-hidden="true">
                {dayWords(d, { weekday: "short" })}
              </div>
            ))}
            {weeks.flat().map((d) => {
              const events = days.get(d) ?? [];
              const cls =
                "cal-cell" +
                (monthOf(d) !== month ? " other" : "") +
                (isWeekend(d) ? " weekend" : "") +
                (d < today ? " past" : "") +
                (d === today ? " today" : "") +
                (d === picked ? " picked" : "");
              const num = <span className="cal-num">{Number(d.slice(8))}</span>;
              if (events.length === 0)
                return (
                  <div key={d} className={cls} aria-current={d === today ? "date" : undefined}>
                    {num}
                  </div>
                );
              return (
                <button
                  key={d}
                  type="button"
                  className={cls}
                  aria-pressed={d === picked}
                  aria-current={d === today ? "date" : undefined}
                  aria-label={
                    `${dayWords(d, { weekday: "long", day: "numeric", month: "long" })}: ` +
                    events.map((e) => e.label).join("; ")
                  }
                  onClick={() => pick(d)}
                >
                  {num}
                  {events.slice(0, events.length > CELL_EVENTS ? CELL_EVENTS - 1 : CELL_EVENTS).map((e, i) => (
                    <span
                      key={i}
                      className={`cal-pill ${e.kind}` + (e.status ? ` st-${e.status}` : "")}
                      title={e.label}
                    >
                      {shortLabel(e)}
                    </span>
                  ))}
                  {events.length > CELL_EVENTS && (
                    <span className="cal-pill more">+{events.length - CELL_EVENTS + 1} more</span>
                  )}
                </button>
              );
            })}
          </div>
        </section>

        <section className="panel cal-side" aria-live="polite">
          {picked ? (
            <>
              <div className="row-split">
                <h3>{dayWords(picked, { weekday: "long", day: "numeric", month: "long" })}</h3>
                <button type="button" className="linklike" onClick={() => pick(picked)}>
                  Coming up
                </button>
              </div>
              {days.has(picked) ? renderEvents(picked) : <p className="muted">Nothing of this kind that day.</p>}
            </>
          ) : (
            <>
              <h3>Coming up</h3>
              {coming.length === 0 && (
                <p className="muted">
                  {filter === "dividend"
                    ? "No dividend dates known yet. They come from Yahoo once a day, for the shares you hold."
                    : "Nothing scheduled."}
                </p>
              )}
              {/* An empty list must not read as "nothing is coming". */}
              {settings.data?.alphavantage_configured === false && (filter === "all" || filter === "earnings") && (
                <p className="cal-missing">
                  Your companies&apos; earnings dates are missing here: they need the free Alpha Vantage key.{" "}
                  <Link to="/settings">Add it in Settings</Link>
                </p>
              )}
              {coming.map((d) => (
                <div key={d} className="cal-coming">
                  <div className="cal-coming-day">
                    {d === today ? "Today" : dayWords(d, { weekday: "short", day: "numeric", month: "short" })}
                  </div>
                  {renderEvents(d)}
                </div>
              ))}
            </>
          )}
        </section>
      </div>
    </>
  );
}
