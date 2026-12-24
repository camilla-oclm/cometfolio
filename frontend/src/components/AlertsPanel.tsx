import { researchPath } from "../globalSearch";
import { FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { api, AlertRow, AlertRule } from "../api/client";
import Icon from "./Icons";
import { useFetch } from "../hooks/useFetch";
import { useSort } from "../hooks/useSort";
import CollapsePanel from "./CollapsePanel";
import TickerInput from "./TickerInput";
import { deleteWithUndo, useHiddenIds } from "../hooks/useDeletes";
import { withoutHidden } from "../pendingDeletes";
import { say } from "../savedNotes";
import { fmtDayStamp, fmtMoney, fmtPct1, toneColor } from "../format";
import { alertConditionText, alertOptionWords, costTriggerText, triggerTone } from "../alertText";
import { Field, EmptyState, ErrorNote, Hint, Pct, SortTh, Spinner, ToneBadge } from "./ui";

const RULES: { value: AlertRule; label: string; pct: boolean }[] = [
  { value: "PRICE_ABOVE", label: "Price above", pct: false },
  { value: "PRICE_BELOW", label: "Price below", pct: false },
  { value: "DAY_GAIN", label: "Day gain of at least", pct: true },
  { value: "DAY_LOSS", label: "Day loss of at least", pct: true },
  { value: "COST_ABOVE", label: "% above my cost", pct: true },
  { value: "COST_BELOW", label: "% below my cost", pct: true },
];

const DAY_RULES: AlertRule[] = ["DAY_GAIN", "DAY_LOSS"];

/** The two switches of a user-made alert: repeat every session (day-move rules
 * only) and regular session only. Shown beside the other actions on a wide
 * screen, in an "Options" fold on a phone. */
export function AlertSwitches({
  alert: r,
  onChange,
}: {
  alert: Pick<AlertRow, "rule" | "repeat" | "session_only">;
  onChange: (o: { repeat?: boolean; session_only?: boolean }) => void;
}) {
  return (
    <>
      {DAY_RULES.includes(r.rule) && (
        <button
          className={`ghost alert-option${r.repeat ? " on" : ""}`}
          type="button"
          aria-pressed={r.repeat}
          title="Fire again at the next session after firing"
          onClick={(e) => {
            e.stopPropagation();
            onChange({ repeat: !r.repeat });
          }}
        >
          Repeat
        </button>
      )}
      <button
        className={`ghost alert-option${r.session_only ? " on" : ""}`}
        type="button"
        aria-pressed={r.session_only}
        title="Ignore pre-market and after-hours prints"
        onClick={(e) => {
          e.stopPropagation();
          onChange({ session_only: !r.session_only });
        }}
      >
        Regular session
      </button>
    </>
  );
}

type NotifPermission = NotificationPermission | "unsupported";

/** Price, day-move and from-my-cost alerts — a panel on the Watchlist page since
 * 2026-09-09 (mobile review D2; /alerts redirects here): the New-alert form
 * collapsed, the table open, the advisor's anchor alerts marked. Visiting
 * the page acknowledges fired alerts (clears the badge). */
export default function AlertsPanel() {
  const rows = useFetch(() => api.alerts(), []);
  // A delete waiting for its 10 seconds (F6) keeps the row hidden, even across a refetch.
  const hiddenAlerts = useHiddenIds("alert");
  const visibleAlerts = useMemo(
    () => (rows.data ? withoutHidden(rows.data, hiddenAlerts) : rows.data),
    [rows.data, hiddenAlerts],
  );
  const sort = useSort(visibleAlerts, {
    condition: (r) => `${r.rule} ${r.threshold}`,
    status: (r) => r.triggered_at,
  });
  const known = useFetch(() => api.knownTickers(), []);
  // A watchlist name removed on this page takes its bell alert with it.
  useEffect(() => {
    const again = () => rows.reload();
    window.addEventListener("watchlist-changed", again);
    return () => window.removeEventListener("watchlist-changed", again);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const navigate = useNavigate();
  const [ticker, setTicker] = useState("");
  const [rule, setRule] = useState<AlertRule>("PRICE_ABOVE");
  const [threshold, setThreshold] = useState("");
  const [notes, setNotes] = useState("");
  const [repeat, setRepeat] = useState(false);
  const [sessionOnly, setSessionOnly] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  // Failures of the per-row actions (re-arm/delete), surfaced above the table.
  const [rowError, setRowError] = useState<string | null>(null);
  const [notifPerm, setNotifPerm] = useState<NotifPermission>(
    typeof Notification === "undefined" ? "unsupported" : Notification.permission
  );

  // Visiting the page acknowledges fired alerts (clears the sidebar badge),
  // but keep the current rows so the "new" highlight survives this visit.
  const acknowledged = useRef(false);
  useEffect(() => {
    if (acknowledged.current) return;
    if (rows.data?.some((r) => r.triggered_at && !r.seen_at)) {
      acknowledged.current = true;
      api
        .markAlertsSeen()
        .then(() => window.dispatchEvent(new Event("alerts-seen")))
        .catch(() => {});
    }
  }, [rows.data]);

  async function add(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      await api.createAlert({
        ticker: ticker.trim().toUpperCase(),
        rule,
        threshold: Number(threshold),
        notes,
        repeat: repeat && DAY_RULES.includes(rule),
        session_only: sessionOnly,
      });
      const pct = RULES.find((r) => r.value === rule)!;
      say(`Alert set: ${ticker.trim().toUpperCase()}, ${pct.label.toLowerCase()} ${threshold}${pct.pct ? "%" : ""}.`);
      setTicker("");
      setThreshold("");
      setNotes("");
      setRepeat(false);
      setSessionOnly(false);
      rows.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const isPctRule = RULES.find((r) => r.value === rule)!.pct;
  const holdingTickers = known.data?.holdings ?? [];
  const watchlistTickers = (known.data?.watchlist ?? []).filter(
    (t) => !holdingTickers.includes(t)
  );

  // The two switches of a user-made alert (the watchlist bell and the advisor's
  // anchor alerts are managed by the app and keep both off).
  async function setOption(r: AlertRow, options: { repeat?: boolean; session_only?: boolean }) {
    try {
      await api.updateAlert(r.id, options);
      setRowError(null);
      rows.reload();
    } catch (err) {
      setRowError((err as Error).message);
    }
  }

  // The user-made alerts carry the two switches; the watchlist bell and the
  // advisor's anchors are managed by the app and have none.
  const hasOptions = (r: AlertRow) => r.watchlist_item_id == null && r.advice_call_id == null;
  const optionButtons = (r: AlertRow) => <AlertSwitches alert={r} onChange={(o) => setOption(r, o)} />;

  // Re-arm, the two switches and delete: the last column on wide screens. On
  // phones the switches move into a small "Options" fold under the status (the
  // chips already say what is on), so the list stays short.
  const alertActions = (r: AlertRow, phone = false) => (
    <span className="alert-actions">
      {!phone && hasOptions(r) && optionButtons(r)}
          {r.triggered_at && (
            <button
              className="ghost"
              title="Arm this alert again"
              onClick={async (e) => {
                e.stopPropagation();
                try {
                  await api.rearmAlert(r.id);
                  setRowError(null);
                  rows.reload();
                } catch (err) {
                  setRowError((err as Error).message);
                }
              }}
            >
              Re-arm
            </button>
          )}{" "}
          <button
            className="danger"
            title="Delete alert"
            onClick={(e) => {
              e.stopPropagation();
              setRowError(null);
              deleteWithUndo({
                kind: "alert",
                id: r.id,
                label: `${r.ticker} alert`,
                path: `/api/alerts/${r.id}`,
                onSent: () => rows.reload(),
                onError: setRowError,
              });
            }}
          >
            <Icon name="close" inline />
          </button>
    </span>
  );

  return (
    <>
      <CollapsePanel title="New alert" className="mt">
        <form onSubmit={add}>
          <div className="form-row">
            <Field label="Ticker">
              <div style={{ display: "flex", gap: 6 }}>
                <select
                  aria-label="Pick one of your tickers"
                  title="Pick one of your holdings or watchlist tickers"
                  value={
                    holdingTickers.includes(ticker) || watchlistTickers.includes(ticker)
                      ? ticker
                      : ""
                  }
                  onChange={(e) => e.target.value && setTicker(e.target.value)}
                  style={{ width: 130 }}
                >
                  <option value="">Pick yours…</option>
                  {holdingTickers.length > 0 && (
                    <optgroup label="Holdings">
                      {holdingTickers.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </optgroup>
                  )}
                  {watchlistTickers.length > 0 && (
                    <optgroup label="Watchlist">
                      {watchlistTickers.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>
                <TickerInput
                  required
                  placeholder="or type any"
                  value={ticker}
                  onChange={setTicker}
                  width={120}
                />
              </div>
            </Field>
            <Field label="Condition">
              <select value={rule} onChange={(e) => setRule(e.target.value as AlertRule)}>
                {RULES.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field label={isPctRule ? "Percent" : "Price (ticker currency)"}>
              <input
                required
                type="number"
                step="any"
                min="0"
                placeholder={isPctRule ? "e.g. 5" : "e.g. 180"}
                value={threshold}
                onChange={(e) => setThreshold(e.target.value)}
                style={{ width: 140 }}
              />
            </Field>
            <Field label="Notes" style={{ flex: 1, minWidth: 140 }}>
              <input
                placeholder="Optional reminder to yourself"
                value={notes}
                onChange={(e) => setNotes(e.target.value)}
              />
            </Field>
            {DAY_RULES.includes(rule) && (
              <Field label="Repeat every session">
                <input
                  type="checkbox"
                  checked={repeat}
                  onChange={(e) => setRepeat(e.target.checked)}
                />
              </Field>
            )}
            <Field label="Regular session only">
              <input
                type="checkbox"
                checked={sessionOnly}
                onChange={(e) => setSessionOnly(e.target.checked)}
              />
            </Field>
            <button type="submit" disabled={saving}>
              {saving ? "Adding…" : "Create alert"}
            </button>
          </div>
        </form>
        {error && <ErrorNote message={error} />}
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          Alerts fire once, then wait until you re-arm them; a day-move alert
          set to repeat fires again at the next session instead. "Regular
          session only" ignores pre-market and after-hours prints.{" "}
          {notifPerm === "default" && (
            <span className="notif-ask">
              <button
                className="ghost"
                type="button"
                onClick={() => Notification.requestPermission().then(setNotifPerm)}
              >
                Enable browser notifications
              </button>
            </span>
          )}
          {notifPerm === "granted" &&
            "Browser notifications are on (shown while a tab is open)."}
          {notifPerm === "denied" &&
            "Browser notifications are blocked — allow them in your browser's site settings."}
        </div>
      </CollapsePanel>

      <div className="panel mt">
        <div className="row-split">
          <h3>Alerts</h3>
          <button className="ghost" onClick={() => rows.reload()}>
            Refresh
          </button>
        </div>
        <Hint>
          A price alert fires when a quote crosses your level, a day-move alert when a name
          moves that much in a session, a from-my-cost alert when the price is that far above
          or below your average cost (it follows the cost as you buy and sell) — checked every
          15 minutes in the background and while the app is open, pushed to Discord when that
          is on. Each fires once, then waits until you re-arm it, unless it repeats (day-move
          alerts only: it fires again at the next session). “call” marks the anchor alerts the advisor arms on its own calls; “target” marks
          one tied to a watchlist target.
        </Hint>
        {rowError && <ErrorNote message={rowError} />}
        {rows.error && <ErrorNote message={rows.error} />}
        {!rows.data ? (
          !rows.error && <Spinner label="Checking alerts…" />
        ) : (visibleAlerts ?? []).length === 0 ? (
          <EmptyState title="No alerts yet">
            Create one above — e.g. "tell me when NVDA drops below my buy target".
          </EmptyState>
        ) : (
          <div className="table-wrap">
            <table className="tight alerts-table">
              <thead>
                <tr>
                  <SortTh label="Ticker" k="ticker" sort={sort} />
                  <SortTh label="Name" k="name" sort={sort} className="hide-sm" />
                  <SortTh label="Condition" k="condition" sort={sort} />
                  <SortTh label="Price" k="price" sort={sort} num className="hide-sm" />
                  <SortTh label="Day" k="day_change_pct" sort={sort} num className="hide-sm" />
                  <SortTh label="To trigger" k="to_trigger_pct" sort={sort} num className="hide-sm" />
                  <SortTh label="Status" k="status" sort={sort} />
                  <SortTh label="Notes" k="notes" sort={sort} className="hide-sm" />
                  <th className="pin-last hide-sm"></th>
                </tr>
              </thead>
              <tbody>
                {sort.rows.map((r) => (
                  <tr
                    key={r.id}
                    className="clickable"
                    title="Open research"
                    onClick={() => navigate(researchPath(r.ticker))}
                  >
                    <td className="ticker-cell">{r.ticker}</td>
                    <td className="name-cell hide-sm">{r.name || "—"}</td>
                    <td>
                      {r.watchlist_item_id != null && (
                        <span
                          title="Linked to a watchlist target — edits to the target keep this alert in sync"
                          className="mark"
                        >
                          target
                        </span>
                      )}
                      {r.advice_call_id != null && (
                        <span
                          title="Watches an advisor call's anchor level — armed by the scorecard while the call stands, retired when it closes (re-armed by the next sync if deleted while the call is open)"
                          className="mark"
                        >
                          call
                        </span>
                      )}
                      {alertConditionText(r.rule, r.threshold, r.currency)}
                      {costTriggerText(r, r.currency) && (
                        <div className="alert-sub">{costTriggerText(r, r.currency)}</div>
                      )}
                      {alertOptionWords(r).length > 0 && (
                        <div className="alert-chips">
                          {alertOptionWords(r).map((w) => (
                            <span key={w} className="alert-chip">
                              {w}
                            </span>
                          ))}
                        </div>
                      )}
                    </td>
                    <td className="num hide-sm">{fmtMoney(r.price, r.currency)}</td>
                    <td className="num hide-sm">
                      <Pct value={r.day_change_pct} />
                    </td>
                    <td className="num hide-sm" style={{ color: toneColor(r.to_trigger_pct) }}>
                      {fmtPct1(r.to_trigger_pct)}
                    </td>
                    <td className="status-cell">
                      {r.triggered_at ? (
                        <ToneBadge tone={triggerTone(r.rule)}>
                          {!r.seen_at && "● "}Fired{" "}
                          {fmtDayStamp(r.triggered_at)}
                          {r.triggered_price != null &&
                            ` @ ${fmtMoney(r.triggered_price, r.currency)}`}
                        </ToneBadge>
                      ) : (
                        <span style={{ color: "var(--muted)" }}>Armed</span>
                      )}
                      {r.triggered_at && r.repeat && (
                        <div className="alert-sub">Comes back at the next session</div>
                      )}
                      {/* Phones: the actions sit under the status, in reach without a
                          sideways scroll (review C1); the last column is for wide screens. */}
                      <div className="show-sm tx-phone-actions">
                        {alertActions(r, true)}
                        {hasOptions(r) && (
                          <details className="alert-more" onClick={(e) => e.stopPropagation()}>
                            <summary>Options</summary>
                            <div className="alert-options">{optionButtons(r)}</div>
                          </details>
                        )}
                      </div>
                    </td>
                    <td className="name-cell hide-sm">{r.notes}</td>
                    <td className="pin-last hide-sm" style={{ whiteSpace: "nowrap" }}>
                      {alertActions(r)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </>
  );
}
