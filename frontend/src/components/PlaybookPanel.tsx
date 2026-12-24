import { researchPath } from "../globalSearch";
import { Link } from "react-router";
import { PlaybookRow, api } from "../api/client";
import { useFetch } from "../hooks/useFetch";
import { fmtDayStamp, fmtNum, fmtPct1, parseServerDate } from "../format";
import { ErrorNote, Hint, Spinner } from "./ui";
import PhoneFold from "./PhoneFold";
import { fmtDay } from "./CallRegistry";

/* The per-holding playbook (2026-09-06 review M6, WP6): one line per
 * holding — the adviser's current stance (the latest Moves bottom line's
 * line on the name), the level that would change it, the next dated event,
 * when it was last reviewed, and the open call's deadline. Read from what
 * the app stores, nothing new is written. */

const KIND_LABELS: Record<string, string> = { review: "CIO review", moves: "Moves", journal: "Journal" };

export function stanceTone(stance: string | null): string {
  if (stance === "add") return "bullish";
  if (stance === "exit") return "bearish";
  if (stance === "trim") return "neutral";
  return "";
}

/** "call at 91.60" · "invalidation 505.50" · "zone 520–545" · "—". */
export function levelText(row: Pick<PlaybookRow, "level_kind" | "level" | "zone_high">): string {
  if (row.level == null) return "—";
  if (row.level_kind === "anchor") return `call at ${fmtNum(row.level)}`;
  if (row.level_kind === "invalidation") return `invalidation ${fmtNum(row.level)}`;
  if (row.level_kind === "zone")
    return `zone ${fmtNum(row.level)}${row.zone_high != null ? `–${fmtNum(row.zone_high)}` : ""}`;
  return fmtNum(row.level);
}

/** "earnings 29 Oct" · "Q1 print 28 Oct" · "—". */
export function eventText(row: Pick<PlaybookRow, "next_event" | "next_event_date">): string {
  if (!row.next_event && !row.next_event_date) return "—";
  const when = row.next_event_date ? fmtDay(row.next_event_date) : "";
  return [row.next_event, when].filter(Boolean).join(" ");
}

/** "Moves · 6 Sep" · "not yet". */
export function reviewedText(row: Pick<PlaybookRow, "last_review_kind" | "last_review_at">): string {
  if (!row.last_review_kind || !row.last_review_at) return "not yet";
  const d = parseServerDate(row.last_review_at);
  return `${KIND_LABELS[row.last_review_kind] ?? row.last_review_kind} · ${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
}

export default function PlaybookPanel() {
  const pb = useFetch(() => api.playbook(), []);
  // Names with a stance or an open call lead; the rest keep their weight
  // order below (2026-09-09 mobile review: a Playbook line that only says
  // "reviewed 9 Sep" is not a play).
  const rows = [...(pb.data?.rows ?? [])].sort(
    (a, b) => Number(!!b.stance || b.open_call_id != null) - Number(!!a.stance || a.open_call_id != null)
  );
  return (
    <PhoneFold
      className="playbook-panel"
      keep="portfolio.playbook"
      title="Playbook"
      note={pb.data?.moves_at ? fmtDayStamp(pb.data.moves_at) : undefined}
      aside={
        pb.data?.moves_at && (
          <span className="muted" style={{ fontSize: 12 }}>
            stances from Moves{" "}
            <Link to={`/advisor?report=${pb.data.moves_report_id}`}>#{pb.data.moves_report_id}</Link>{" "}
            · {fmtDayStamp(pb.data.moves_at)}
          </span>
        )
      }
    >
      <Hint>
        One line per holding: the adviser's stance (the action word of the latest Moves bottom
        line on the name), the level that would change it (the open call's anchor, else the
        watchlist's invalidation or zone), the next dated event, when any lens last reviewed it,
        and the open call's deadline. Read from what is stored — nothing here is a new opinion.
      </Hint>
      {pb.error && <ErrorNote message={pb.error} />}
      {!pb.data ? (
        !pb.error && <Spinner label="Loading playbook…" />
      ) : rows.length === 0 ? (
        <div className="muted" style={{ fontSize: 13, marginTop: 8 }}>
          No holdings yet.
        </div>
      ) : (
        <div className="table-wrap" style={{ marginTop: 8 }}>
          <table className="playbook-table">
            <thead>
              <tr>
                <th>Ticker</th>
                <th className="hide-sm">Weight</th>
                <th className="hide-sm">Stance</th>
                <th className="hide-sm">Level</th>
                <th className="hide-sm">Next event</th>
                <th className="hide-sm">Reviewed</th>
                <th className="hide-sm">Open call</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.ticker}>
                  <td className="ticker-cell">
                    <Link to={researchPath(r.ticker)} title="Open research">
                      {r.ticker}
                    </Link>
                    {r.name && (
                      <div className="name muted small" title={r.name}>
                        {r.name}
                      </div>
                    )}
                    <div className="show-sm small muted">
                      {[levelText(r) !== "—" ? levelText(r) : null, eventText(r) !== "—" ? eventText(r) : null, reviewedText(r)]
                        .filter(Boolean)
                        .join(" · ")}
                    </div>
                    {/* The phone folds the stance here (review F9): it was the
                        third column, and the third column scrolled off-screen. */}
                    {(r.stance || r.open_call_id != null) && (
                      <div className="show-sm small stance-fold">
                        {r.stance && (
                          <span className={`badge ${stanceTone(r.stance)}`} title={r.stance_text || undefined}>
                            {r.stance}
                          </span>
                        )}
                        {r.open_call_id != null && (
                          <span className="muted">
                            {r.stance ? " · " : ""}
                            open call: {r.open_call_action}
                            {r.act_by ? ` · by ${fmtDay(r.act_by)}` : ""}
                          </span>
                        )}
                        {r.stance_text && <div className="muted stance-line">{r.stance_text}</div>}
                      </div>
                    )}
                  </td>
                  <td className="hide-sm">{r.weight_pct != null ? fmtPct1(r.weight_pct) : "—"}</td>
                  <td className="hide-sm">
                    {r.stance ? (
                      <span className={`badge ${stanceTone(r.stance)}`} title={r.stance_text || undefined}>
                        {r.stance}
                      </span>
                    ) : (
                      <span className="muted" title="The latest Moves bottom line did not name this holding">
                        —
                      </span>
                    )}
                    {r.stance_text && (
                      <div className="muted small stance-line" title={r.stance_text}>
                        {r.stance_text}
                      </div>
                    )}
                  </td>
                  <td className="hide-sm" title="The open call's anchor, else the watchlist row's invalidation or zone">
                    {levelText(r)}
                  </td>
                  <td className="hide-sm">{eventText(r)}</td>
                  <td className="hide-sm muted" title="The newest report of any lens whose bottom line names this holding">
                    {reviewedText(r)}
                  </td>
                  <td className="hide-sm">
                    {r.open_call_id != null ? (
                      <span title="A standing call on this name — see the Today table">
                        {r.open_call_action}
                        {r.act_by ? ` · by ${fmtDay(r.act_by)}` : ""}
                      </span>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </PhoneFold>
  );
}
