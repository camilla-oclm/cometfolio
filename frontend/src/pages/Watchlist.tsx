import { newsPath, researchPath } from "../globalSearch";
import { parseDecimal } from "../amount";
import { FormEvent, Fragment, ReactNode, useState } from "react";
import { Link, useNavigate } from "react-router";
import { api, NewsBrief, WatchlistPatch, WatchlistRow } from "../api/client";
import Icon from "../components/Icons";
import { useFetch } from "../hooks/useFetch";
import { useSort } from "../hooks/useSort";
import {
  fmtAge,
  fmtDayStamp,
  fmtMoney,
  fmtNum,
  fmtPct1,
  toneColor,
} from "../format";
import CollapsePanel from "../components/CollapsePanel";
import TickerInput from "../components/TickerInput";
import TransactionForm from "../components/TransactionForm";
import { say } from "../savedNotes";
import { deleteWithUndo, useVisible } from "../hooks/useDeletes";
import ColumnChooser, { columnView, useColumnChoice, usePhoneColumns } from "../components/ColumnChooser";
import { ColumnDef } from "../columnChoice";
import { WATCHLIST_PHONE } from "../phoneColumns";
import AlertsPanel from "../components/AlertsPanel";
import MarkdownLite from "../components/MarkdownLite";
import {
  effectiveFilter,
  matchesThemeFilter,
  ThemeChip,
  ThemeFilter,
  ThemePicker,
  ThemesState,
  useStoredThemeFilter,
  useThemes,
} from "../components/Themes";
import {
  EmptyState,
  ErrorNote,
  extendedKind,
  PageHead,
  Field,
  Fold,
  Pct,
  PriceCell,
  SortTh,
  Spinner,
} from "../components/ui";

/** What each merged column sorts by (2026-11-14 review C1): Price / Day by the
 * day's move, Target / To target by the distance to the target, Zone /
 * Invalidation by the distance to the zone. Typed, so a renamed row field
 * breaks the build rather than the sort. */
export const MERGED_SORT_KEYS = {
  priceDay: "day_change_pct",
  targetGap: "to_target_pct",
  zoneGap: "to_zone_pct",
} as const satisfies Record<string, keyof WatchlistRow>;

/** Which cell of a row is being edited inline. */
type EditField = "target" | "notes" | "zone" | "invalidation" | "event";

/** "520-545" / "520 – 545" / "520 to 545" -> [520, 545]; one price, "520",
 * is a zone of its own -> [520, 520]; "" -> null (clear);
 * anything else -> undefined (keep editing). */
export function parseZoneDraft(draft: string): [number, number] | null | undefined {
  const t = draft.trim();
  if (t === "") return null;
  const one = /^\d[\d.,]*$/.test(t) ? parseDecimal(t) : undefined;
  if (one !== undefined) return one > 0 ? [one, one] : undefined;
  const m = t.match(/^(\d[\d.,]*)\s*(?:-|–|—|to|\s)\s*(\d[\d.,]*)$/i);
  if (!m) return undefined;
  const low = parseDecimal(m[1]);
  const high = parseDecimal(m[2]);
  if (low === undefined || high === undefined || low <= 0 || low > high) return undefined;
  return [low, high];
}

/** "2026-11-12 Q4 earnings" -> a date and a label; "Q4 earnings" -> the
 * label alone; "" -> clear both. */
export function parseEventDraft(draft: string): { date: string | null; label: string } {
  const t = draft.trim();
  const m = t.match(/^(\d{4}-\d{2}-\d{2})\s*(.*)$/);
  if (m) return { date: m[1], label: m[2].trim() };
  return { date: null, label: t };
}

/** The Zone column's text: "520–545" plus where the price sits. */
export function zoneText(r: WatchlistRow): string {
  if (r.zone_low == null || r.zone_high == null) return "";
  return r.zone_low === r.zone_high ? fmtNum(r.zone_low) : `${fmtNum(r.zone_low)}–${fmtNum(r.zone_high)}`;
}

function eventDraft(r: WatchlistRow): string {
  return [r.next_event_date, r.next_event].filter(Boolean).join(" ");
}

/** Split the watchlist into the names still only watched and the ones now
 * held (2026-09-10): a bought name leaves the Watching table for a "Now
 * held" line. Its row stays — the Playbook and the digests still read its
 * zone and invalidation — until one tap removes it. */
export function partitionHeld<T extends { ticker: string }>(
  rows: T[],
  holdings: string[]
): { watching: T[]; held: T[] } {
  const set = new Set(holdings.map((h) => h.toUpperCase()));
  return {
    watching: rows.filter((r) => !set.has(r.ticker.toUpperCase())),
    held: rows.filter((r) => set.has(r.ticker.toUpperCase())),
  };
}

/** Remove a watchlist name with undo. Its bell alert goes with it on the
 * server, so the Alerts panel reloads once the delete is sent. */
function removeWatchlistName(
  r: WatchlistRow,
  reload: () => void,
  onError: (m: string | null) => void,
) {
  deleteWithUndo({
    kind: "watchlist",
    id: r.id,
    label: `${r.ticker} from the watchlist`,
    path: `/api/watchlist/${r.id}`,
    onSent: () => {
      reload();
      window.dispatchEvent(new Event("watchlist-changed"));
    },
    onError,
  });
}

const WATCHLIST_COLUMNS: ColumnDef[] = [
  { key: "ticker", label: "Ticker", locked: true },
  { key: "name", label: "Name" },
  { key: "theme", label: "Theme" },
  { key: "price", label: "Price and day" },
  { key: "trend", label: "Trend" },
  { key: "rsi", label: "RSI(14)" },
  { key: "vs200", label: "vs 200-day" },
  { key: "target", label: "Target" },
  { key: "zone", label: "Zone and invalidation" },
  { key: "sent", label: "Sentiment" },
];

export default function Watchlist() {
  const rows = useFetch(() => api.watchlistQuotes(), []);
  // Names that are held now leave the Watching table (review, 2026-09-10).
  const known = useFetch(() => api.knownTickers(), []);
  // A delete waiting for its 10 seconds (F6) keeps the row hidden, even across a refetch.
  const visibleRows = useVisible("watchlist", rows.data ?? []);
  const { watching, held: nowHeld } = partitionHeld(visibleRows, known.data?.holdings ?? []);
  // The investor's themes (2026-11-01): a chip under every ticker, filter
  // pills over the table, the picker on the row.
  const themes = useThemes();
  const [storedFilter, setThemeFilter] = useStoredThemeFilter();
  const themeFilter = effectiveFilter(storedFilter, themes.themes);
  const shown = watching.filter((r) => matchesThemeFilter(r.ticker, themes.byTicker, themeFilter));
  const sort = useSort(rows.data ? shown : rows.data, {
    theme: (r) => themes.byTicker.get(r.ticker)?.name ?? null,
  });
  const navigate = useNavigate();
  // The columns shown (F4), kept per browser. Theme only exists with themes.
  const cols = useColumnChoice("watchlist.columns", WATCHLIST_COLUMNS);
  const phoneCols = usePhoneColumns(WATCHLIST_PHONE);
  const { show, cls } = columnView(cols, phoneCols);
  const chooserCols =
    themes.themes.length > 0 ? WATCHLIST_COLUMNS : WATCHLIST_COLUMNS.filter((c) => c.key !== "theme");
  const shownCount = chooserCols.filter((c) => show(c.key) && !c.locked).length;
  // Hidden at once, sent after the toast's 10 seconds (F6).
  const removeName = (r: WatchlistRow) => removeWatchlistName(r, rows.reload, setBellError);
  const [ticker, setTicker] = useState("");
  const [addTheme, setAddTheme] = useState("");
  const [target, setTarget] = useState("");
  const [notes, setNotes] = useState("");
  const [zone, setZone] = useState("");
  const [invalidation, setInvalidation] = useState("");
  const [event, setEvent] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // Latest-brief peek: one expanded row at a time, briefs cached per ticker.
  const [expanded, setExpanded] = useState<number | null>(null);
  const [briefs, setBriefs] = useState<Record<string, NewsBrief | "loading" | "none">>({});
  // Inline editing of a row's target price or notes (Enter saves, Esc cancels).
  const [editing, setEditing] = useState<{ id: number; field: EditField } | null>(null);
  const [draft, setDraft] = useState("");
  // The name a trade was just recorded for. A bought one leaves the table with
  // its open row, so the page says where it went.
  const [recorded, setRecorded] = useState<string | null>(null);
  // Errors from the target-bell arm/disarm calls (e.g. no live quote).
  const [bellError, setBellError] = useState<string | null>(null);

  function beginEdit(r: WatchlistRow, field: EditField) {
    setEditing({ id: r.id, field });
    setDraft(
      field === "target"
        ? r.target_price != null
          ? String(r.target_price)
          : ""
        : field === "zone"
          ? r.zone_low != null && r.zone_high != null
            ? r.zone_low === r.zone_high
              ? String(r.zone_low)
              : `${r.zone_low}-${r.zone_high}`
            : ""
          : field === "invalidation"
            ? r.invalidation != null
              ? String(r.invalidation)
              : ""
            : field === "event"
              ? eventDraft(r)
              : r.notes
    );
  }

  async function commitEdit() {
    if (!editing) return;
    const { id, field } = editing;
    try {
      let patch: WatchlistPatch;
      if (field === "target" || field === "invalidation") {
        const trimmed = draft.trim();
        const value = trimmed === "" ? null : Number(trimmed);
        if (value !== null && (!Number.isFinite(value) || value <= 0)) return; // keep editing
        patch = field === "target" ? { target_price: value } : { invalidation: value };
      } else if (field === "zone") {
        const parsed = parseZoneDraft(draft);
        if (parsed === undefined) return; // keep editing: "low-high" wanted
        patch = parsed === null ? { zone_low: null, zone_high: null } : { zone_low: parsed[0], zone_high: parsed[1] };
      } else if (field === "event") {
        const { date, label } = parseEventDraft(draft);
        patch = { next_event: label, next_event_date: date };
      } else {
        patch = { notes: draft };
      }
      await api.updateWatchlist(id, patch);
      setError(null);
      // Only close this edit session — not one the user opened on another cell
      // while the PATCH was in flight.
      setEditing((cur) => (cur && cur.id === id && cur.field === field ? null : cur));
      rows.reload();
    } catch (err) {
      // Surface the failure and keep the edit session open so the draft isn't lost.
      setError((err as Error).message);
    }
  }

  async function add(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      const parsedZone = parseZoneDraft(zone);
      if (parsedZone === undefined) throw new Error("Type the price you would buy at, or a range: 520 or 500-520");
      const ev = parseEventDraft(event);
      await api.addWatchlist(
        ticker.trim().toUpperCase(),
        target ? Number(target) : null,
        notes,
        {
          ...(parsedZone ? { zone_low: parsedZone[0], zone_high: parsedZone[1] } : {}),
          ...(invalidation.trim() ? { invalidation: Number(invalidation) } : {}),
          ...(ev.label || ev.date ? { next_event: ev.label, next_event_date: ev.date } : {}),
        },
        addTheme ? Number(addTheme) : null
      );
      say(
        `Watching ${ticker.trim().toUpperCase()}.` +
          (parsedZone || target ? " Press the bell beside a price to be told when it gets there." : ""),
      );
      setTicker("");
      setTarget("");
      setNotes("");
      setZone("");
      setInvalidation("");
      setEvent("");
      // The theme pick stays: names often come in batches of one theme.
      rows.reload();
      if (addTheme) themes.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function togglePeek(r: WatchlistRow) {
    if (expanded === r.id) {
      setExpanded(null);
      return;
    }
    setExpanded(r.id);
    // Re-fetch on every expand: a brief written by a later sweep should show,
    // and a transient failure should retry next time instead of sticking for
    // the page lifetime as "no brief stored".
    setBriefs((b) => ({ ...b, [r.ticker]: "loading" }));
    try {
      const brief = await api.latestBrief(r.ticker);
      setBriefs((b) => ({ ...b, [r.ticker]: brief }));
    } catch {
      setBriefs((b) => ({ ...b, [r.ticker]: "none" }));
    }
  }

  return (
    <>
      <PageHead title="Watchlist" at={rows.updatedAt} />

      <CollapsePanel title="Add to watchlist">
        <form onSubmit={add}>
          <div className="form-row">
            <Field label="Ticker">
              <TickerInput
                required
                placeholder="e.g. NVDA"
                value={ticker}
                onChange={setTicker}
                width={140}
              />
            </Field>
            <Field label="Target price">
              <input
                type="number"
                step="any"
                min="0"
                placeholder="Optional"
                value={target}
                onChange={(e) => setTarget(e.target.value)}
                style={{ width: 120 }}
              />
            </Field>
            <Field label="Buy at">
              <input
                placeholder="520 or 500-520"
                value={zone}
                onChange={(e) => setZone(e.target.value)}
                style={{ width: 120 }}
                title="The price, or the range, you would buy at"
              />
            </Field>
            <Field label="Give up below">
              <input
                type="number"
                step="any"
                min="0"
                placeholder="Optional"
                value={invalidation}
                onChange={(e) => setInvalidation(e.target.value)}
                style={{ width: 110 }}
                title="Below this price you would no longer want it"
              />
            </Field>
            <Field label="Next event" style={{ minWidth: 160 }}>
              <input
                placeholder="2026-11-12 Q4 earnings"
                value={event}
                onChange={(e) => setEvent(e.target.value)}
                title="The next dated catalyst — an optional YYYY-MM-DD first, then a label"
              />
            </Field>
            {themes.themes.length > 0 && (
              <Field label="Theme">
                <select
                  value={addTheme}
                  onChange={(e) => setAddTheme(e.target.value)}
                  style={{ width: 170 }}
                >
                  <option value="">No theme</option>
                  {themes.themes.map((t) => (
                    <option key={t.id} value={String(t.id)}>
                      {t.name}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            <Field label="Notes" style={{ flex: 1, minWidth: 140 }}>
              <input
                placeholder="Why are you watching it?"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </Field>
            <button type="submit" disabled={saving}>
              {saving ? "Adding…" : "Watch"}
            </button>
          </div>
        </form>
        {error && <ErrorNote message={error} />}
      </CollapsePanel>

      <div className="panel mt">
        <div className="row-split">
          <h3>Watching</h3>
          <div className="holdings-tools">
            <ColumnChooser cols={chooserCols} choice={cols} phone={phoneCols} />
            <button className="ghost" onClick={() => rows.reload()} disabled={rows.loading}>
              {rows.loading && rows.data ? "Refreshing…" : "Refresh"}
            </button>
          </div>
        </div>
        {bellError && <ErrorNote message={bellError} />}
        {recorded && (
          <div className="recorded-note" role="status">
            Transaction recorded for <b>{recorded}</b>. <Link to="/portfolio">See it in Portfolio</Link>
          </div>
        )}
        {/* Full spinner only on the very first load — useFetch keeps the
            previous rows during a reload(), so every note/target/bell/remove
            action would otherwise blank the table for the whole quote fetch. */}
        {rows.loading && !rows.data ? (
          <Spinner label="Fetching quotes…" />
        ) : rows.error ? (
          <ErrorNote message={rows.error} />
        ) : watching.length === 0 ? (
          <EmptyState title={nowHeld.length ? "Every watched name is held now" : "Watchlist is empty"}>
            Add tickers you're researching — you'll see price, trend and RSI at a glance.
          </EmptyState>
        ) : (
          <>
          {themes.themes.length > 0 && (
            <ThemeFilter
              themes={themes.themes}
              tickers={watching.map((r) => r.ticker)}
              byTicker={themes.byTicker}
              value={themeFilter}
              onChange={setThemeFilter}
            />
          )}
          <div className="table-wrap">
            <table className="tight">
              <thead>
                <tr>
                  <SortTh label="Ticker" k="ticker" sort={sort} />
                  {show("name") && <SortTh label="Name" k="name" sort={sort} className={cls("name")} />}
                  {themes.themes.length > 0 && show("theme") && (
                    <SortTh label="Theme" k="theme" sort={sort} className={cls("theme")} />
                  )}
                  {/* Merged columns (2026-11-14 review C1). Each sorts by its
                      second figure: Price / Day by the day's move, Target by the
                      distance to it, Zone by the distance to the zone. */}
                  {show("price") && <SortTh className={cls("price")} label={<>Price<br />Day</>} k={MERGED_SORT_KEYS.priceDay} sort={sort} num />}
                  {show("trend") && <SortTh label="Trend" k="trend" sort={sort} className={cls("trend")} />}
                  {show("rsi") && <SortTh label="RSI(14)" k="rsi14" sort={sort} num className={cls("rsi")} />}
                  {show("vs200") && <SortTh label="vs 200-day" k="vs_sma200_pct" sort={sort} num className={cls("vs200")} />}
                  {show("target") && <SortTh className={cls("target")} label={<>Target<br />To target</>} k={MERGED_SORT_KEYS.targetGap} sort={sort} num />}
                  {show("zone") && <SortTh label={<>Zone<br />Invalidation</>} k={MERGED_SORT_KEYS.zoneGap} sort={sort} className={cls("zone")} />}
                  {show("sent") && <SortTh label="Sent." k="sentiment_avg" sort={sort} className={cls("sent")} />}
                  <th className="hide-sm pin-last"></th>
                </tr>
              </thead>
              <tbody>
                {sort.rows.map((r) => (
                  <Fragment key={r.id}>
                    <tr
                      className="clickable"
                      title="Open research"
                      onClick={() => navigate(researchPath(r.ticker))}
                    >
                      <td className="ticker-cell" style={{ whiteSpace: "nowrap" }}>
                        <button
                          className="ghost row-expander"
                          aria-expanded={expanded === r.id}
                          title={
                            expanded === r.id
                              ? "Hide row details"
                              : "Row details & latest deep-dive brief"
                          }
                          onClick={(e) => {
                            e.stopPropagation();
                            togglePeek(r);
                          }}
                        >
                          {expanded === r.id ? "▾" : "▸"}
                        </button>
                        {r.ticker}
                        {/* Phones: the theme under the ticker (desktop has
                            its own Theme column with the picker). */}
                        {themes.byTicker.get(r.ticker) && (
                          <div className="show-sm">
                            <span className="ticker-theme">
                              <ThemeChip theme={themes.byTicker.get(r.ticker)!} />
                            </span>
                          </div>
                        )}
                        {r.next_earnings && (
                          <div
                            className="muted"
                            style={{ fontSize: 10.5, marginLeft: 28 }}
                            title="Next scheduled report date (Alpha Vantage earnings calendar)"
                          >
                            reports{" "}
                            {new Date(r.next_earnings + "T00:00:00").toLocaleDateString(
                              undefined,
                              { month: "short", day: "numeric" }
                            )}
                          </div>
                        )}
                      </td>
                      {show("name") && <td className={cls("name", "name-cell")}>{r.name || "—"}</td>}
                      {themes.themes.length > 0 && show("theme") && (
                        <td className={cls("theme")}>
                          <ThemePicker
                            ticker={r.ticker}
                            themes={themes.themes}
                            onChanged={themes.reload}
                            onError={setBellError}
                          />
                        </td>
                      )}
                      {show("price") && (
                      <td className={cls("price", "num price-cell")}>
                        <PriceCell
                          price={r.price}
                          currency={r.currency}
                          close={r.last_close}
                          kind={extendedKind(r)}
                          day={r.day_change_pct}
                          showClose
                        />
                      </td>
                      )}
                      {show("trend") && (
                      <td className={cls("trend")}>
                        <TrendLabel trend={r.trend} />
                      </td>
                      )}
                      {show("rsi") && (
                      <td className={cls("rsi", "num")}>
                        <RsiValue rsi={r.rsi14} />
                      </td>
                      )}
                      {show("vs200") && (
                      <td className={cls("vs200", "num")}>
                        <Pct value={r.vs_sma200_pct} />
                      </td>
                      )}
                      {show("target") && (
                      <td className={cls("target", "num target-cell")}>
                        {/* The target price is a wide-screen line (a phone
                            edits it in the ▸ row); the distance to it, with
                            the bell, is what a phone keeps. */}
                        <div
                          className="hide-sm"
                          style={{ cursor: "text" }}
                          title="Click to edit the target price (empty clears it)"
                          onClick={(e) => {
                            e.stopPropagation();
                            if (!(editing?.id === r.id && editing.field === "target"))
                              beginEdit(r, "target");
                          }}
                        >
                          <EditableValue
                            active={editing?.id === r.id && editing.field === "target"}
                            num
                            display={fmtMoney(r.target_price, r.currency)}
                            draft={draft}
                            setDraft={setDraft}
                            onCommit={commitEdit}
                            onCancel={() => setEditing(null)}
                          />
                        </div>
                        <div className="price-sub" style={{ color: toneColor(r.to_target_pct) }}>
                          {fmtPct1(r.to_target_pct)}
                          <TargetBell row={r} reload={rows.reload} onError={setBellError} />
                        </div>
                      </td>
                      )}
                      {show("zone") && (
                      <td className={cls("zone", "zone-cell")}>
                        <div
                          style={{ cursor: "text" }}
                          title="The buy zone (click to edit as low-high; empty clears it)"
                          onClick={(e) => {
                            e.stopPropagation();
                            if (!(editing?.id === r.id && editing.field === "zone")) beginEdit(r, "zone");
                          }}
                        >
                          <EditableValue
                            active={editing?.id === r.id && editing.field === "zone"}
                            display={<ZoneCell row={r} />}
                            draft={draft}
                            setDraft={setDraft}
                            onCommit={commitEdit}
                            onCancel={() => setEditing(null)}
                          />
                          {!(editing?.id === r.id && editing.field === "zone") && (
                            <ZoneBell row={r} reload={rows.reload} onError={setBellError} />
                          )}
                        </div>
                        <div
                          className="price-sub"
                          style={{ cursor: "text" }}
                          title="The level below which the thesis is void (click to edit; empty clears it)"
                          onClick={(e) => {
                            e.stopPropagation();
                            if (!(editing?.id === r.id && editing.field === "invalidation"))
                              beginEdit(r, "invalidation");
                          }}
                        >
                          <EditableValue
                            active={editing?.id === r.id && editing.field === "invalidation"}
                            num
                            display={<InvalidationCell row={r} />}
                            draft={draft}
                            setDraft={setDraft}
                            onCommit={commitEdit}
                            onCancel={() => setEditing(null)}
                          />
                        </div>
                      </td>
                      )}
                      {show("sent") && (
                      <td className={cls("sent")}>
                        <SentimentDot row={r} />
                      </td>
                      )}
                      <td className="hide-sm pin-last">
                        <button
                          className="danger"
                          title="Remove from watchlist"
                          onClick={(e) => {
                            e.stopPropagation();
                            setError(null);
                            removeName(r);
                          }}
                        >
                          <Icon name="close" inline />
                        </button>
                      </td>
                    </tr>
                    {expanded === r.id && (
                      <tr>
                        <td
                          colSpan={shownCount + 2}
                          style={{ background: "var(--panel-2, transparent)" }}
                        >
                          {/* Sticky-left so the panel stays put (and readable)
                              even when the table is scrolled horizontally. */}
                          <div
                            style={{
                              position: "sticky",
                              left: 0,
                              maxWidth: "min(900px, calc(100vw - 72px))",
                              // The table's cells are nowrap; the panel is
                              // prose — restore wrapping for its subtree.
                              whiteSpace: "normal",
                            }}
                          >
                            <RowDetails
                              row={r}
                              editing={editing}
                              draft={draft}
                              setDraft={setDraft}
                              beginEdit={beginEdit}
                              commitEdit={commitEdit}
                              cancelEdit={() => setEditing(null)}
                              reload={rows.reload}
                              onError={setBellError}
                              themes={themes}
                              onAdding={() => setRecorded(null)}
                              onRecorded={() => {
                                setRecorded(r.ticker);
                                known.reload();
                              }}
                            />
                            <BriefPeek ticker={r.ticker} brief={briefs[r.ticker]} />
                          </div>
                        </td>
                      </tr>
                    )}
                  </Fragment>
                ))}
              </tbody>
            </table>
          </div>
          {shown.length === 0 && (
            <div className="muted" style={{ fontSize: 13, padding: "10px 2px" }}>
              No watched name in this theme.{" "}
              <button type="button" className="ghost" onClick={() => setThemeFilter("all")}>
                Show all
              </button>
            </div>
          )}
          </>
        )}
        {nowHeld.length > 0 && (
          <Fold summary={`Now held (${nowHeld.length}) — bought since being watched`} className="small">
            <div className="muted" style={{ fontSize: 12, margin: "4px 0 6px" }}>
              These names sit in the Portfolio now. The watchlist row is kept for the Playbook's zone
              and invalidation; remove it once its notes are no longer needed.
            </div>
            {nowHeld.map((r) => (
              <div key={r.id} className="row-split" style={{ padding: "4px 0", fontSize: 13 }}>
                <span>
                  <Link to={researchPath(r.ticker)}>
                    <strong>{r.ticker}</strong>
                  </Link>
                  {r.name ? <span className="muted"> · {r.name}</span> : null}
                  <span className="muted"> · in the Portfolio</span>
                </span>
                <button
                  type="button"
                  className="ghost"
                  onClick={() => {
                    setBellError(null);
                    removeName(r);
                  }}
                >
                  Remove
                </button>
              </div>
            ))}
          </Fold>
        )}
      </div>

      {/* Alerts live here since 2026-09-09 (mobile review D2): the names
          you watch and the levels you watch them at, on one page. */}
      <AlertsPanel />
    </>
  );
}

/** Mobile stand-in for the hidden table columns (show-sm): the technical
 * read, news facts, and the same editable target/notes the desktop cells
 * offer — so nothing requires sideways scrolling on a phone. */
function RowDetails({
  row: r,
  editing,
  draft,
  setDraft,
  beginEdit,
  commitEdit,
  cancelEdit,
  reload,
  onError,
  themes,
  onAdding,
  onRecorded,
}: {
  row: WatchlistRow;
  editing: { id: number; field: EditField } | null;
  draft: string;
  setDraft: (v: string) => void;
  beginEdit: (r: WatchlistRow, field: EditField) => void;
  commitEdit: () => void;
  cancelEdit: () => void;
  reload: () => void;
  onError: (msg: string | null) => void;
  themes: ThemesState;
  onAdding: () => void;
  onRecorded: () => void;
}) {
  const [adding, setAdding] = useState(false);
  const isEditing = (field: EditField) =>
    editing?.id === r.id && editing.field === field;
  return (
    <div style={{ padding: "8px 4px 0" }}>
      {r.name && (
        <div className="muted show-sm" style={{ fontSize: 12, marginBottom: 6 }}>
          {r.name}
        </div>
      )}
      <div
        className="row-details-grid"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Wide screens read these four here (2026-11-14 review C1); the
            rest are table columns there and only a phone needs them. */}
        <span className="muted">Sentiment</span>
        <span>
          <SentimentChip row={r} />
        </span>
        <span className="muted">News</span>
        <span>
          <NewsAge row={r} />
        </span>
        <span className="muted">Next event</span>
        <span onClick={() => !isEditing("event") && beginEdit(r, "event")}>
          <EditableValue
            active={isEditing("event")}
            display={<EventCell row={r} />}
            draft={draft}
            setDraft={setDraft}
            onCommit={commitEdit}
            onCancel={cancelEdit}
          />
        </span>
        <span className="muted">Notes</span>
        <span onClick={() => !isEditing("notes") && beginEdit(r, "notes")}>
          <EditableValue
            active={isEditing("notes")}
            display={r.notes || <span className="muted">—</span>}
            draft={draft}
            setDraft={setDraft}
            onCommit={commitEdit}
            onCancel={cancelEdit}
          />
        </span>
        <span className="muted show-sm">Theme</span>
        <span className="show-sm">
          <ThemePicker
            ticker={r.ticker}
            themes={themes.themes}
            onChanged={themes.reload}
            onError={onError}
          />
        </span>
        <span className="muted show-sm">Trend</span>
        <span className="show-sm">
          <TrendLabel trend={r.trend} />
        </span>
        <span className="muted show-sm">RSI(14)</span>
        <span className="show-sm">
          <RsiValue rsi={r.rsi14} />
        </span>
        <span className="muted show-sm">vs 200-day</span>
        <span className="show-sm">
          <Pct value={r.vs_sma200_pct} />
        </span>
        <span className="muted show-sm">Target</span>
        <span className="show-sm" onClick={() => !isEditing("target") && beginEdit(r, "target")}>
          <EditableValue
            active={isEditing("target")}
            num
            display={fmtMoney(r.target_price, r.currency)}
            draft={draft}
            setDraft={setDraft}
            onCommit={commitEdit}
            onCancel={cancelEdit}
          />
        </span>
        <span className="muted show-sm">Target alert</span>
        <span className="show-sm">
          {r.target_price != null ? (
            <TargetBell row={r} reload={reload} onError={onError} />
          ) : (
            <span className="muted">—</span>
          )}
        </span>
        <span className="muted show-sm">Buy at</span>
        <span className="show-sm" onClick={() => !isEditing("zone") && beginEdit(r, "zone")}>
          <EditableValue
            active={isEditing("zone")}
            display={<ZoneCell row={r} />}
            draft={draft}
            setDraft={setDraft}
            onCommit={commitEdit}
            onCancel={cancelEdit}
          />
          {!isEditing("zone") && <ZoneBell row={r} reload={reload} onError={onError} />}
        </span>
        <span className="muted show-sm">Give up below</span>
        <span className="show-sm" onClick={() => !isEditing("invalidation") && beginEdit(r, "invalidation")}>
          <EditableValue
            active={isEditing("invalidation")}
            num
            display={<InvalidationCell row={r} />}
            draft={draft}
            setDraft={setDraft}
            onCommit={commitEdit}
            onCancel={cancelEdit}
          />
        </span>
      </div>
      <div className="row-details-acts">
        {!adding && (
          <button
            type="button"
            onClick={() => {
              onAdding();
              setAdding(true);
            }}
          >
            Add transaction
          </button>
        )}
        {/* The desktop remove column is hidden on phones — removal lives here. */}
        <button
          className="danger show-sm"
          onClick={(e) => {
            e.stopPropagation();
            onError(null);
            removeWatchlistName(r, reload, onError);
          }}
        >
          Remove from watchlist
        </button>
      </div>
      {adding && (
        <div className="holding-tx-form">
          <TransactionForm
            forTicker={r.ticker}
            onSaved={() => {
              setAdding(false);
              onRecorded();
            }}
            onCancel={() => setAdding(false)}
          />
        </div>
      )}
    </div>
  );
}

function EditInput({
  num,
  draft,
  setDraft,
  onCommit,
  onCancel,
}: {
  num?: boolean;
  draft: string;
  setDraft: (v: string) => void;
  onCommit: () => void;
  onCancel: () => void;
}) {
  return (
    <input
      autoFocus
      type={num ? "number" : "text"}
      step={num ? "any" : undefined}
      min={num ? "0" : undefined}
      value={draft}
      style={{ width: num ? 90 : 180, padding: "2px 6px" }}
      onChange={(e) => setDraft(e.target.value)}
      onClick={(e) => e.stopPropagation()}
      onBlur={onCommit}
      onKeyDown={(e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          onCommit();
        }
        if (e.key === "Escape") onCancel();
      }}
    />
  );
}

/** The "notify me at target" bell. Hidden without a target; dim = target set
 * but silent; solid = armed; red dot = fired. Click: off→arm, armed→off,
 * fired→re-arm at the current target (server re-picks the direction). */
function TargetBell({
  row: r,
  reload,
  onError,
}: {
  row: WatchlistRow;
  reload: () => void;
  onError: (msg: string | null) => void;
}) {
  if (r.target_price == null) return null;
  const armed = r.alert_id != null && r.alert_triggered_at == null;
  const fired = r.alert_id != null && r.alert_triggered_at != null;
  const title = fired
    ? `Target alert fired — click to re-arm at ${fmtMoney(r.target_price, r.currency)}`
    : armed
      ? `Alerting when price ${r.alert_rule === "PRICE_BELOW" ? "≤" : "≥"} ` +
        `${fmtMoney(r.target_price, r.currency)} — click to turn off`
      : "Notify me when the price reaches the target";
  return (
    <button
      type="button"
      className="ghost bell"
      title={title}
      aria-label={title}
      aria-pressed={armed}
      style={{ opacity: armed || fired ? 1 : 0.6 }}
      onClick={async (e) => {
        e.stopPropagation(); // the row itself navigates to /research
        onError(null);
        try {
          if (armed) await api.disarmTargetAlert(r.id);
          else await api.armTargetAlert(r.id); // off→arm; fired→re-arm
          reload();
        } catch (err) {
          onError((err as Error).message);
        }
      }}
    >
      {fired && <span style={{ color: "var(--red)" }}>● </span>}
      <Icon name="alerts" inline />
    </button>
  );
}

/** The buy zone's bell: an ordinary alert at the top of the zone, so it tells
 * you when the price has come down to it. Listed with the other alerts. */
export function ZoneBell({
  row: r,
  reload,
  onError,
}: {
  row: WatchlistRow;
  reload: () => void;
  onError: (msg: string | null) => void;
}) {
  const [busy, setBusy] = useState(false);
  if (r.zone_high == null) return null;
  const fired = r.zone_alert_triggered_at != null;
  const armed = r.zone_alert_id != null && !fired;
  const at = fmtMoney(r.zone_high, r.currency);
  const title = fired
    ? `The price came down to ${at}. Press to be told again`
    : armed
      ? `You will be told when the price is at or below ${at}. Press to turn it off`
      : `Tell me when the price comes down to ${at}`;
  return (
    <button
      type="button"
      className="ghost bell"
      title={title}
      aria-label={title}
      aria-pressed={armed}
      disabled={busy}
      style={{ opacity: armed || fired ? 1 : 0.6 }}
      onClick={async (e) => {
        e.stopPropagation(); // the row itself navigates to /research
        onError(null);
        setBusy(true);
        try {
          if (armed) {
            await api.deleteAlert(r.zone_alert_id!);
            say(`Alert on ${r.ticker} turned off.`);
          } else {
            if (fired) await api.rearmAlert(r.zone_alert_id!);
            else
              await api.createAlert({
                ticker: r.ticker, rule: "PRICE_BELOW", threshold: r.zone_high!, notes: "Buy zone",
              });
            say(`You will be told when ${r.ticker} is at or below ${at}.`);
          }
          window.dispatchEvent(new Event("watchlist-changed")); // the Alerts list below
          reload();
        } catch (err) {
          onError((err as Error).message);
        } finally {
          setBusy(false);
        }
      }}
    >
      {fired && <span style={{ color: "var(--red)" }}>● </span>}
      <Icon name="alerts" inline />
    </button>
  );
}

/** The buy zone with where the price sits: a green dot inside it, the %
 * move to its nearest edge outside (negative = the dip hasn't come). */
export function ZoneCell({ row: r }: { row: WatchlistRow }) {
  const text = zoneText(r);
  if (!text) return <span className="muted">—</span>;
  if (r.in_zone)
    return (
      <span title="The price is inside the buy zone now">
        <span style={{ color: "var(--green)" }}>●</span> {text}
      </span>
    );
  if (r.to_zone_pct == null) return <>{text}</>;
  const below = r.to_zone_pct < 0;
  return (
    <span title={below ? "The zone sits below the price — the dip hasn't come" : "The price is already under the zone"}>
      {text}{" "}
      <span className="muted" style={{ fontSize: 11 }}>
        ({fmtPct1(r.to_zone_pct)})
      </span>
    </span>
  );
}

/** The invalidation level, red once the price is below it. */
export function InvalidationCell({ row: r }: { row: WatchlistRow }) {
  if (r.invalidation == null) return <span className="muted">—</span>;
  return (
    <span
      style={r.invalidated ? { color: "var(--red)", fontWeight: 600 } : undefined}
      title={r.invalidated ? "Breached — the thesis is void until you reset it" : "The thesis is void below this level"}
    >
      {r.invalidated ? "below " : "<"}
      {fmtNum(r.invalidation)}
    </span>
  );
}

/** The next dated catalyst you stated, else the calendar's next report date. */
export function EventCell({ row: r }: { row: WatchlistRow }) {
  if (r.next_event || r.next_event_date) {
    const when = r.next_event_date
      ? new Date(r.next_event_date + "T00:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" })
      : null;
    return (
      <span title="Your own next event for this name">
        {when && <strong>{when}</strong>}
        {when && r.next_event ? " · " : ""}
        {r.next_event}
      </span>
    );
  }
  if (r.next_earnings)
    return (
      <span className="muted" title="No event stated — the calendar's next scheduled report date">
        {new Date(r.next_earnings + "T00:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" })}{" "}
        earnings
      </span>
    );
  return <span className="muted">—</span>;
}

function TrendLabel({ trend }: { trend: WatchlistRow["trend"] }) {
  if (trend === "up") return <span style={{ color: "var(--green)" }}>▲ Up</span>;
  if (trend === "down") return <span style={{ color: "var(--red)" }}>▼ Down</span>;
  return <>—</>;
}

function RsiValue({ rsi }: { rsi: number | null }) {
  return <span style={{ color: rsiColor(rsi) }}>{fmtNum(rsi, 0)}</span>;
}

/** Click-to-edit cell body: the display value with a pencil hint, swapped
 * for an EditInput while its field is being edited. Shared by the desktop
 * cells and the mobile detail panel. */
function EditableValue({
  active,
  num,
  display,
  draft,
  setDraft,
  onCommit,
  onCancel,
}: {
  active: boolean;
  num?: boolean;
  display: ReactNode;
  draft: string;
  setDraft: (v: string) => void;
  onCommit: () => void;
  onCancel: () => void;
}) {
  if (active) {
    return (
      <EditInput
        num={num}
        draft={draft}
        setDraft={setDraft}
        onCommit={onCommit}
        onCancel={onCancel}
      />
    );
  }
  return (
    <>
      {display} <span className="muted"><Icon name="edit" inline /></span>
    </>
  );
}

/** The table's sentiment: a coloured dot (the words live in the ▸ row). */
function SentimentDot({ row }: { row: WatchlistRow }) {
  if (!row.sentiment_label) return <span className="muted">—</span>;
  const color =
    row.sentiment_label === "bullish"
      ? "var(--green)"
      : row.sentiment_label === "bearish"
        ? "var(--red)"
        : "var(--muted)";
  const title =
    `${row.sentiment_label}: avg score ${row.sentiment_avg?.toFixed(2)} over ${row.sentiment_analyzed} ` +
    `analyzed article${row.sentiment_analyzed === 1 ? "" : "s"}` +
    (row.sentiment_flipped ? " — flipped since the previous sweep" : "");
  return (
    <span title={title} aria-label={title} style={{ color, whiteSpace: "nowrap" }}>
      ●{row.sentiment_flipped && <strong> new</strong>}
    </span>
  );
}

function SentimentChip({ row }: { row: WatchlistRow }) {
  if (!row.sentiment_label) {
    return <span className="muted">—</span>;
  }
  const color =
    row.sentiment_label === "bullish"
      ? "var(--green)"
      : row.sentiment_label === "bearish"
        ? "var(--red)"
        : "var(--muted)";
  const title =
    `Avg score ${row.sentiment_avg?.toFixed(2)} over ${row.sentiment_analyzed} ` +
    `analyzed article${row.sentiment_analyzed === 1 ? "" : "s"}` +
    (row.prev_sentiment_label && row.sentiment_flipped
      ? ` — flipped from ${row.prev_sentiment_label} since the previous sweep`
      : "");
  return (
    <span title={title} style={{ color, whiteSpace: "nowrap" }}>
      {row.sentiment_label}
      {row.sentiment_flipped && <strong> new</strong>}
    </span>
  );
}

function NewsAge({ row }: { row: WatchlistRow }) {
  if (!row.latest_news_at) {
    return <span className="muted">—</span>;
  }
  const title = `${row.articles_7d} article${row.articles_7d === 1 ? "" : "s"} in the last 7 days`;
  return (
    <span className="muted" title={title} style={{ whiteSpace: "nowrap" }}>
      {fmtAge(row.latest_news_at)}
      {row.articles_7d > 0 ? ` · ${row.articles_7d}/wk` : ""}
    </span>
  );
}

function BriefPeek({
  ticker,
  brief,
}: {
  ticker: string;
  brief: NewsBrief | "loading" | "none" | undefined;
}) {
  if (brief === undefined || brief === "loading") {
    return <Spinner label="Loading the latest brief…" />;
  }
  if (brief === "none") {
    return (
      <div className="muted" style={{ padding: "8px 4px" }}>
        No deep-dive brief stored for {ticker} yet — run one from the News page.
      </div>
    );
  }
  return (
    <div style={{ padding: "8px 4px", maxWidth: 900 }}>
      <div className="muted" style={{ fontSize: 12, marginBottom: 6 }}>
        Latest deep-dive brief · {fmtDayStamp(brief.created_at)} ·{" "}
        {brief.model} · {brief.article_count} article{brief.article_count === 1 ? "" : "s"} ·{" "}
        <Link to={newsPath(ticker)} onClick={(e) => e.stopPropagation()}>
          open in News
        </Link>
      </div>
      <MarkdownLite text={brief.content} />
    </div>
  );
}

function rsiColor(rsi: number | null): string {
  if (rsi == null) return "var(--muted)";
  if (rsi >= 70) return "var(--red)";
  if (rsi <= 30) return "var(--green)";
  return "var(--text)";
}
