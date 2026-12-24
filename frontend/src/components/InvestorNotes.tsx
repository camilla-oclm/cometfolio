import { researchPath } from "../globalSearch";
import { FormEvent, useState } from "react";
import { Link } from "react-router";
import { InvestorNote, api } from "../api/client";
import Icon from "./Icons";
import PhoneFold from "./PhoneFold";
import { useFetch, useReloadOn } from "../hooks/useFetch";
import { deleteWithUndo, useVisible } from "../hooks/useDeletes";
import TickerDatalist from "./TickerDatalist";
import { ThemeDot, useThemes } from "./Themes";
import { Field, ErrorNote, Hint, Spinner } from "./ui";
import { parseServerDate } from "../format";

/* Advise the adviser (2026-09-06 review WP5b): dated, topical input from
 * the investor — "hold through the print, the 10-Q is the tell" — distinct
 * from the standing mandate (Settings → Investor policy) and from the
 * removed Ask lane. Open notes ride the INVESTOR NOTES section of every
 * lens digest until that lens acknowledged them (the report must adopt the
 * note as a call or say why not); a standing note rides every time until
 * archived. Acknowledgement is stamped by the first report whose digest
 * carried the note; what the record then shows is read back on the row. */

const KIND_LABELS: Record<string, string> = {
  review: "Risk review",
  moves: "Moves",
  journal: "Journal",
};

/** The note's acknowledgement state: awaiting the next report, or
 * acknowledged by the first report that carried it (and every lens
 * since), with what the call record shows those reports did about a
 * note on one name. */
export function noteState(n: InvestorNote): { text: string; pending: boolean; hint: string } {
  if (n.acknowledged_report_id == null) {
    return {
      pending: true,
      text: n.standing ? "standing · rides every report" : "awaiting the next report",
      hint: "Rides the next digest of every lens; the report must acknowledge it — adopt it as a call, or say why not",
    };
  }
  const first = KIND_LABELS[n.acknowledged_kind ?? ""] ?? n.acknowledged_kind ?? "a report";
  const others = n.acknowledged_kinds
    .filter((k) => k !== n.acknowledged_kind)
    .map((k) => KIND_LABELS[k] ?? k);
  let call = "";
  if (n.ticker) {
    call =
      n.call_outcome === "opened"
        ? ` · a ${n.ticker} call opened`
        : n.call_outcome === "affirmed"
          ? ` · the ${n.ticker} call re-affirmed`
          : " · no call";
  } else if (n.theme_id != null) {
    // A note on a theme: a call on any of its members counts.
    call =
      n.call_outcome === "opened"
        ? " · a call in the theme opened"
        : n.call_outcome === "affirmed"
          ? " · a call in the theme re-affirmed"
          : " · no call";
  }
  return {
    pending: false,
    text:
      `acknowledged by ${first} #${n.acknowledged_report_id}` +
      (others.length ? ` and ${others.join(", ")}` : "") +
      call +
      (n.standing ? " · standing" : ""),
    hint: "The first report whose digest carried the note, and every lens that has read it since; whether a call on the name followed is read from the scorecard record, not from the report's words",
  };
}

/** The form's "About" choice as the API's scope: one ticker, one theme
 * ("theme:<id>"), or neither — the portfolio. */
export function noteScope(
  about: string,
  ticker: string
): { ticker: string | null; theme_id: number | null } {
  if (about === "ticker") return { ticker: ticker.trim().toUpperCase() || null, theme_id: null };
  if (about.startsWith("theme:")) {
    const id = Number(about.slice("theme:".length));
    return { ticker: null, theme_id: Number.isInteger(id) && id > 0 ? id : null };
  }
  return { ticker: null, theme_id: null };
}

function fmtDay(iso: string): string {
  return parseServerDate(iso).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/** One note as a row: date · name or portfolio · the words · its state. */
export function NoteRow({
  note,
  onArchive,
  onUnarchive,
  onDelete,
  busy = false,
}: {
  note: InvestorNote;
  onArchive?: () => void;
  onUnarchive?: () => void;
  onDelete?: () => void;
  busy?: boolean;
}) {
  const state = noteState(note);
  return (
    <div className="note-row">
      <span className="when" title={parseServerDate(note.created_at).toLocaleString()}>
        {fmtDay(note.created_at)}
      </span>
      <div className="body">
        <div>
          {note.ticker ? (
            <Link to={researchPath(note.ticker)} className="note-chip" title="Open research">
              {note.ticker}
            </Link>
          ) : note.theme_id != null ? (
            <span
              className="note-chip theme-note-chip"
              title={note.theme_name ? `A note on the theme ${note.theme_name}` : "A note on a theme since deleted"}
            >
              {note.theme_name ? (
                <>
                  <ThemeDot color={note.theme_color ?? 0} />
                  <span className="theme-name">{note.theme_name}</span>
                </>
              ) : (
                "deleted theme"
              )}
            </span>
          ) : (
            <span className="note-chip" title="A note on the portfolio as a whole">
              portfolio
            </span>
          )}
          {note.standing && (
            <span className="note-chip standing" title="Binds like the policy: rides every report until archived">
              standing
            </span>
          )}
          {note.text}
        </div>
        <div className={`note-state${state.pending ? " pending" : ""}`} title={state.hint}>
          {state.text}
          {note.acknowledged_report_id != null && (
            <>
              {" · "}
              <Link to={`/advisor?report=${note.acknowledged_report_id}`} className="muted" title="Open the report">
                report →
              </Link>
            </>
          )}
        </div>
      </div>
      {onArchive && (
        <button
          type="button"
          className="ghost"
          disabled={busy}
          title="Archive — out of every digest, kept under Earlier"
          onClick={onArchive}
        >
          <Icon name="close" inline />
        </button>
      )}
      {onUnarchive && (
        <button type="button" className="ghost" disabled={busy} title="Back into the digests" onClick={onUnarchive}>
          Restore
        </button>
      )}
      {onDelete && (
        <button type="button" className="ghost" disabled={busy} title="Delete for good" onClick={onDelete}>
          Delete
        </button>
      )}
    </div>
  );
}

/** The Advise-the-adviser panel: a note form, the open notes with their
 * acknowledgement state, and the archived ones under Earlier. `onChanged`
 * fires after any write (the page may bump other panels). */
export default function InvestorNotesPanel({
  version = 0,
  onChanged,
}: {
  version?: number;
  onChanged?: () => void;
}) {
  const notes = useFetch(() => api.investorNotes(), []);
  useReloadOn(version, notes.reload);
  // What a new note is about (2026-11-02): the portfolio, one ticker, or
  // one of the investor's themes ("theme:<id>").
  const themes = useThemes();
  const [about, setAbout] = useState("portfolio");
  const [ticker, setTicker] = useState("");
  const [text, setText] = useState("");
  const [standing, setStanding] = useState(false);
  const [saving, setSaving] = useState(false);
  // The form opens on demand (2026-09-09 review F21): it was always open,
  // three fields and a button, even with no notes.
  const [adding, setAdding] = useState(false);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const changed = () => {
    notes.reload();
    onChanged?.();
  };

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      await api.createInvestorNote({ ...noteScope(about, ticker), text, standing });
      setText("");
      setTicker("");
      setAbout("portfolio");
      setStanding(false);
      setAdding(false);
      changed();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function write(id: number, fn: () => Promise<unknown>) {
    setError(null);
    setBusyId(id);
    try {
      await fn();
      changed();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusyId(null);
    }
  }

  // Hidden at once; sent after the toast's 10 seconds (or when the page is left).
  function removeNote(n: InvestorNote) {
    setError(null);
    deleteWithUndo({
      kind: "note",
      id: n.id,
      label: "note",
      path: `/api/advisor/notes/${n.id}`,
      onSent: changed,
      onError: setError,
    });
  }

  const all = useVisible("note", notes.data?.notes ?? []);
  const open = all.filter((n) => n.archived_at == null);
  const earlier = all.filter((n) => n.archived_at != null);

  return (
    <PhoneFold
      className="notes-panel"
      keep="advisor.notes"
      title="Notes to the adviser"
      note={notes.data ? open.length || "none" : undefined}
    >
      <div className="row-split">
        <span className="muted small">
          Dated notes the next report must acknowledge — adopt as a call, or say why not.
        </span>
        {!adding && (
          <button type="button" className="ghost" onClick={() => setAdding(true)}>
            Add a note
          </button>
        )}
      </div>
      {adding && (
      <form className="form-row" style={{ marginTop: 8, alignItems: "flex-end" }} onSubmit={submit}>
        <Field label="About">
          <select value={about} onChange={(e) => setAbout(e.target.value)} style={{ width: 190 }}>
            <option value="portfolio">The whole portfolio</option>
            <option value="ticker">One ticker…</option>
            {themes.themes.length > 0 && (
              <optgroup label="A theme">
                {themes.themes.map((t) => (
                  <option key={t.id} value={`theme:${t.id}`}>
                    {t.name}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </Field>
        {about === "ticker" && (
          <Field label="Ticker">
            <input
              required
              autoFocus
              list="note-tickers"
              placeholder="e.g. NVDA"
              value={ticker}
              maxLength={20}
              onChange={(e) => setTicker(e.target.value.toUpperCase())}
              style={{ width: 110 }}
            />
            <TickerDatalist id="note-tickers" />
          </Field>
        )}
        <Field label="Note" style={{ flex: 1, minWidth: 220 }}>
          <input
            required
            maxLength={1000}
            placeholder="e.g. hold MRK through the print — the 10-Q is the tell"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </Field>
        <label
          className="muted"
          style={{ fontSize: 12, display: "flex", alignItems: "center", gap: 4, paddingBottom: 8 }}
          title="A standing note binds like the policy: it rides every report until you archive it. A plain note is listed to each lens once."
        >
          <input type="checkbox" checked={standing} onChange={(e) => setStanding(e.target.checked)} />
          standing
        </label>
        <button type="submit" disabled={saving || !text.trim()}>
          {saving ? "Saving…" : "Save note"}
        </button>
        <button type="button" className="ghost" onClick={() => setAdding(false)}>
          Cancel
        </button>
      </form>
      )}
      {error && <ErrorNote message={error} />}
      {notes.error && <ErrorNote message={notes.error} />}
      {!notes.data ? (
        !notes.error && <Spinner label="Loading notes…" />
      ) : open.length === 0 ? (
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          No open notes.{" "}
          <Hint>
            A note rides the next digest of every lens under INVESTOR NOTES and wakes the lenses
            in the One Button; the report must adopt it as a call or say why not. A standing
            note binds like the policy and rides every report until you archive it. A note can
            be about the whole portfolio, one ticker, or one of your themes — the report then reads
            the theme with its members, and a call on any of them counts as following it.
          </Hint>
        </div>
      ) : (
        <div style={{ marginTop: 8 }}>
          {open.map((n) => (
            <NoteRow
              key={n.id}
              note={n}
              busy={busyId === n.id}
              onArchive={() => write(n.id, () => api.updateInvestorNote(n.id, { archived: true }))}
            />
          ))}
        </div>
      )}
      {earlier.length > 0 && (
        <details style={{ marginTop: 8 }}>
          <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
            Earlier ({earlier.length})
          </summary>
          {earlier.map((n) => (
            <NoteRow
              key={n.id}
              note={n}
              busy={busyId === n.id}
              onUnarchive={() => write(n.id, () => api.updateInvestorNote(n.id, { archived: false }))}
              onDelete={() => removeNote(n)}
            />
          ))}
        </details>
      )}
    </PhoneFold>
  );
}
