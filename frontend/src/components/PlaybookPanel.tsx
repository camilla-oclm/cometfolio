import { researchPath } from "../globalSearch";
import { Link } from "react-router";
import { PlaybookRow, api } from "../api/client";
import { useFetch, useReloadOn } from "../hooks/useFetch";
import { fmtDayStamp, fmtNum, fmtPct1, parseServerDate, todayLocalISO } from "../format";
import { ErrorNote, Hint, Spinner } from "./ui";
import PhoneFold from "./PhoneFold";
import { adviserWords, fmtDay, isWaiting } from "./CallRegistry";

/* The per-holding playbook (2026-09-06 review M6, WP6): one line per
 * holding — the adviser's current stance (the latest Moves bottom line's
 * line on the name), the level that would change it, the next dated event,
 * when it was last reviewed, and the open call's deadline. Read from what
 * the app stores, nothing new is written. */

const KIND_LABELS: Record<string, string> = { review: "Risk review", moves: "Moves", journal: "Journal" };

export function stanceTone(stance: string | null): string {
  if (stance === "add") return "bullish";
  if (stance === "exit") return "bearish";
  if (stance === "trim") return "neutral";
  return "";
}

/** "suggested at 91.60" · "give up below 505.50" · "buy at 520–545" · "—". */
export function levelText(row: Pick<PlaybookRow, "level_kind" | "level" | "zone_high">): string {
  if (row.level == null) return "—";
  if (row.level_kind === "anchor") return `suggested at ${fmtNum(row.level)}`;
  if (row.level_kind === "invalidation") return `give up below ${fmtNum(row.level)}`;
  if (row.level_kind === "zone")
    return `buy at ${fmtNum(row.level)}${row.zone_high != null ? `–${fmtNum(row.zone_high)}` : ""}`;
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
  if (!row.last_review_kind || !row.last_review_at) return "no report yet";
  const d = parseServerDate(row.last_review_at);
  return `${KIND_LABELS[row.last_review_kind] ?? row.last_review_kind} · ${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}`;
}

/** The report's line without its number and the share's name, which the row
 * has already: "1. KO (Coca-Cola) — buy ~$100 after …" reads "Buy ~$100 after …"
 * and fits. */
export function viewText(row: Pick<PlaybookRow, "ticker" | "stance_text">): string {
  const line = row.stance_text.replace(/^\d+[.)]\s+/, "");
  const rest = line.startsWith(row.ticker)
    ? line.slice(row.ticker.length).replace(/^\s*(\([^()]*(\([^()]*\))?[^()]*\))?\s*[—–:,-]+\s*/, "")
    : line;
  return adviserWords(rest || line);
}

/** "buy · waits for 28 Oct" · "buy · by 12 Nov" · "buy". */
export function suggestionText(
  row: Pick<PlaybookRow, "open_call_action" | "act_by" | "waits_for" | "act_from">,
  today: string = todayLocalISO()
): string {
  const when =
    row.waits_for && isWaiting({ act_from: row.act_from }, today)
      ? `waits for ${fmtDay(row.waits_for)}`
      : row.act_by
        ? `by ${fmtDay(row.act_by)}`
        : null;
  return [row.open_call_action, when].filter(Boolean).join(" · ");
}

/** Has the adviser something to say about the share now: a line in the latest
 * Moves report, or a suggestion still open? */
export function isNamed(row: Pick<PlaybookRow, "stance" | "stance_text" | "open_call_id">): boolean {
  return !!row.stance || !!row.stance_text || row.open_call_id != null;
}

/** The adviser's view inside a holding's open row on Portfolio: the same
 * words as its line in the table on the Adviser page. */
export function AdviserNote({ row }: { row: PlaybookRow }) {
  const facts = [
    row.open_call_id != null ? `open suggestion: ${suggestionText(row)}` : null,
    row.level != null ? levelText(row) : null,
    // The earnings date is among the row's own facts.
    row.next_event && row.next_event !== "earnings" ? eventText(row) : null,
  ].filter(Boolean);
  return (
    <div className="holding-adviser">
      <h4>Adviser</h4>
      <div>
        {row.stance && <span className={`badge ${stanceTone(row.stance)}`}>{row.stance}</span>}
        {row.stance_text && <span>{viewText(row)}</span>}
        <div className="muted small">
          {facts.length > 0 && `${facts.join(" · ")} · `}
          {row.stance_report_id != null && row.stance_at ? (
            <Link to={`/advisor?report=${row.stance_report_id}`} title="Open the report on the Adviser page">
              Moves report, {fmtDayStamp(row.stance_at)}
            </Link>
          ) : (
            <Link to="/advisor" title="The list where you can answer it">
              Adviser page
            </Link>
          )}
        </div>
      </div>
    </div>
  );
}

export default function PlaybookPanel({
  version = 0,
  onOpenReport,
}: {
  version?: number;
  /** On the page that shows the reports: bring this one up. */
  onOpenReport?: (id: number) => void;
}) {
  const pb = useFetch(() => api.playbook(), []);
  useReloadOn(version, pb.reload);
  // Names with a stance or an open call lead; the rest keep their weight
  // order below (2026-09-09 mobile review: a Playbook line that only says
  // "reviewed 9 Sep" is not a play).
  const rows = [...(pb.data?.rows ?? [])].sort((a, b) => Number(isNamed(b)) - Number(isNamed(a)));
  const movesId = pb.data?.moves_report_id ?? null;
  return (
    <PhoneFold
      className="playbook-panel"
      keep="portfolio.playbook"
      title="Adviser's view of each share"
      note={pb.data?.moves_at ? fmtDayStamp(pb.data.moves_at) : undefined}
      aside={
        pb.data?.moves_at && (
          <span className="muted" style={{ fontSize: 12 }}>
            from Moves report{" "}
            <Link
              to={`/advisor?report=${movesId}`}
              onClick={() => {
                if (movesId != null) onOpenReport?.(movesId);
              }}
            >
              #{movesId}
            </Link>{" "}
            · {fmtDayStamp(pb.data.moves_at)}
          </span>
        )
      }
    >
      <Hint>
        One line per share you hold: what the adviser last said about it (add, trim, exit, hold or
        watch), the price that would change its mind, the next date to know, which report last
        looked at it, and the suggestion that is open now. All from reports already written. A dash
        under View means the last Moves report had nothing to say about that share. Earnings dates
        come from a US calendar, so shares listed in Europe have none.
      </Hint>
      {pb.error && <ErrorNote message={pb.error} />}
      {!pb.data ? (
        !pb.error && <Spinner label="Loading the adviser's view…" />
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
                <th className="hide-sm">View</th>
                <th className="hide-sm">Key price</th>
                <th className="hide-sm">Next event</th>
                <th className="hide-sm">Last looked at</th>
                <th className="hide-sm">Open suggestion</th>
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
                            suggestion: {suggestionText(r)}
                          </span>
                        )}
                        {r.stance_text && <div className="muted stance-line">{viewText(r)}</div>}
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
                      <span className="muted" title="The latest Moves report did not name this share">
                        —
                      </span>
                    )}
                    {r.stance_text && (
                      <div className="muted small stance-line" title={r.stance_text}>
                        {viewText(r)}
                      </div>
                    )}
                  </td>
                  <td className="hide-sm" title="The price the adviser would act at, else your own buy or give-up price">
                    {levelText(r)}
                  </td>
                  <td className="hide-sm">{eventText(r)}</td>
                  <td className="hide-sm muted" title="The newest report that names this share">
                    {reviewedText(r)}
                  </td>
                  <td className="hide-sm">
                    {r.open_call_id != null ? (
                      <span title="See the list on the Adviser page">
                        {suggestionText(r)}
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
