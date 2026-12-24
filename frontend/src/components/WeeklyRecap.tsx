import { Link } from "react-router";
import { RecapResponse, api } from "../api/client";
import { useFetch, useReloadOn } from "../hooks/useFetch";
import { actionTone, fmtDay } from "./CallRegistry";

/* The Monday recap (2026-09-06 review WP3, M5): what happened to the calls
 * over the last Monday-to-Sunday week — opened, followed, lapsed, stood down,
 * reversed, windows closed — each with the row's own dated note, and where
 * the record stands. It lives inside the Advisor page's Scorecard as a fold
 * that is collapsed by default — every day, Mondays included (2026-09-14: it
 * used to open on Mondays and filled the phone screen; the Dashboard's own
 * Monday copy went the same day for the same reason). One backend read
 * (/api/advisor/recap) over the same rows the scorecard shows, so the
 * recap can never disagree with the panel. */

export const RECAP_EVENT_LABELS: Record<string, string> = {
  opened: "opened",
  followed: "followed ✓",
  order_placed: "order placed",
  declined: "declined",
  lapsed: "lapsed",
  stood_down: "stood down",
  reversed: "reversed",
  window_closed: "window closed · unacted",
  expired: "judging window closed",
};

/** The recap's body — summary paragraph + one line per event, newest
 * first. Split from the fetching wrapper so tests render it directly. */
export function RecapBody({ data }: { data: RecapResponse }) {
  return (
    <>
      <p className="recap-summary">{data.summary}</p>
      {data.items.length > 0 && (
        <div style={{ marginTop: 8 }}>
          {data.items.map((i) => (
            <div key={`${i.call_id}-${i.event}`} className="recap-item">
              <span className="day">{fmtDay(i.day)}</span>
              <span>
                <Link to="/advisor" title="Open the Advisor page">
                  <strong>{i.ticker}</strong>
                </Link>{" "}
                <span className={`badge ${actionTone(i.action)}`}>{i.action}</span>{" "}
                <span className="event">{RECAP_EVENT_LABELS[i.event] ?? i.event}</span>
                {i.note && <div className="note">{i.note}</div>}
              </span>
            </div>
          ))}
        </div>
      )}
    </>
  );
}

/** The fold inside the Scorecard: nothing while loading (the panel around
 * it already shows its own state), then the week's span as the summary,
 * closed until tapped. */
export default function WeeklyRecap({ version = 0 }: { version?: number }) {
  const recap = useFetch(() => api.advisorRecap(), []);
  useReloadOn(version, recap.reload);
  const data = recap.data;
  if (!data) return null;
  const span = `${fmtDay(data.week_start)} – ${fmtDay(data.week_end)}`;
  return (
    <details style={{ marginTop: 10 }}>
      <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
        Last week · {span}
      </summary>
      <RecapBody data={data} />
    </details>
  );
}
