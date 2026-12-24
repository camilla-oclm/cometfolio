import { newsPath } from "../globalSearch";
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, CalendarEvent, EarningsEventDetail } from "../api/client";
import { useFetch } from "../hooks/useFetch";
import { AsOf, EmptyState, ErrorNote, Spinner } from "../components/ui";
import MarkdownLite from "../components/MarkdownLite";
import { fmtPct1, todayLocalISO } from "../format";
import { macroTableNeedsUpdate } from "../txRules";

/* The Calendar tab: ~60 days back and ahead as an agenda — market events on
 * the names you track (earnings from the Alpha Vantage cache, best-effort
 * dividend dates, official macro release dates) interleaved with the
 * advisor's standing calls — one row per call on its act-by day, or on the
 * day it resolved, in the scorecard's own state (2026-09-06 review, U8). Agenda
 * over month-grid on purpose: phone-first, and quiet stretches compress
 * into one line instead of empty boxes. History stays collapsed behind an
 * "Earlier" line so the page still opens on today; a past earnings row
 * taps open into a card with the stored call transcript's summary. */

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

// A quiet stretch longer than this collapses into one thin line.
const GAP_DAYS = 10;

function dayNum(iso: string): Date {
  return new Date(iso + "T00:00:00");
}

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
  const [filter, setFilter] = useState("all");
  const [showPast, setShowPast] = useState(false);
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

  const { past, upcoming } = useMemo(() => {
    const shown = (feed.data?.events ?? []).filter(
      (e) => filter === "all" || e.kind === filter
    );
    const byDay = new Map<string, CalendarEvent[]>();
    for (const e of shown) {
      const list = byDay.get(e.date) ?? [];
      list.push(e);
      byDay.set(e.date, list);
    }
    const days = [...byDay.entries()].sort(([a], [b]) => a.localeCompare(b));
    return {
      past: days.filter(([iso]) => iso < today),
      upcoming: days.filter(([iso]) => iso >= today),
    };
  }, [feed.data, filter, today]);

  const pastCount = past.reduce((n, [, evs]) => n + evs.length, 0);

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

  const renderDays = (days: [string, CalendarEvent[]][], isPast: boolean) =>
    days.map(([iso, events], i) => {
      const d = dayNum(iso);
      const prev = i > 0 ? dayNum(days[i - 1][0]) : null;
      const gapDays = prev
        ? Math.round((d.getTime() - prev.getTime()) / 86_400_000)
        : 0;
      const newMonth =
        i === 0 || (prev !== null && prev.getMonth() !== d.getMonth());
      return (
        <div key={iso}>
          {newMonth && (
            <div className="cal-month">
              {d.toLocaleDateString(undefined, {
                month: "long",
                year: "numeric",
              })}
            </div>
          )}
          {!newMonth && gapDays > GAP_DAYS && (
            <div className="cal-gap">quiet · {gapDays - 1} days</div>
          )}
          <div
            className={
              "cal-day" + (iso === today ? " today" : "") + (isPast ? " past" : "")
            }
          >
            <div className="cal-rail">
              <div className="dow">
                {d.toLocaleDateString(undefined, { weekday: "short" })}
              </div>
              <div className="num">{d.getDate()}</div>
            </div>
            <div className="cal-events">
              {events.map((e, j) => {
                // A PAST earnings print opens the stored call transcript's
                // summary card; an advisor row opens the Advisor page, whose
                // Today table carries the call.
                const earningsTap = isPast && e.kind === "earnings" && !!e.ticker;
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
                          <span className="cal-held">
                            {" "}
                            HELD {fmtPct1(weights.get(e.ticker!)!)}
                          </span>
                        )}
                        {e.held && !weights.has(e.ticker ?? "") && (
                          <span className="cal-held"> HELD</span>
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
          </div>
        </div>
      );
    });

  if (feed.loading) return <Spinner label="Loading calendar…" />;

  return (
    <>
      <h1 className="page-title">Calendar</h1>
      <p className="page-sub">
        <span className="hide-sm">
          Market events on your names and the advisor's calls on their act-by days, sixty days
          out; history collects under Earlier.
        </span>
        <AsOf at={feed.updatedAt} />
      </p>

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
            onClick={() => setFilter(f.key)}
          >
            {f.key !== "all" && <span className={`cal-dot ${f.key}`} />}
            {f.label}
          </button>
        ))}
      </div>

      {past.length === 0 && upcoming.length === 0 ? (
        <EmptyState icon="📅" title="Nothing scheduled in the window">
          Earnings dates need the Alpha Vantage key in Settings; macro dates
          and advisor deadlines appear on their own.
        </EmptyState>
      ) : (
        <div className="panel cal-panel">
          {past.length > 0 && (
            <button
              type="button"
              className="cal-past-toggle"
              onClick={() => setShowPast((s) => !s)}
            >
              {showPast ? "▾" : "▸"} Earlier · {pastCount} event
              {pastCount === 1 ? "" : "s"}
            </button>
          )}
          {showPast && renderDays(past, true)}
          {renderDays(upcoming, false)}
        </div>
      )}
    </>
  );
}
