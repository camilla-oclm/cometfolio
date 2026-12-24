import { FormEvent, useState } from "react";

import { DividendSuggestion, DividendSuggestions, api } from "../api/client";
import { fmtDay, fmtMoney, todayLocalISO } from "../format";
import { foldRows, suggestionKey, suggestionMath, waitingLine } from "../income";
import { ErrorNote, Field, Fold, Hint } from "./ui";

/** Stage 9 (E1): the dividends the book looks owed and has no record of,
 * worked out from Yahoo's stored history: shares held before the ex-date ×
 * the amount per share. A suggestion is not a transaction until Confirm
 * records it. Nothing shows when there is nothing to confirm. */
export default function DividendsToConfirm({
  data,
  onChanged,
}: {
  data: DividendSuggestions | null;
  onChanged: () => void;
}) {
  const [openKey, setOpenKey] = useState<string | null>(null);
  const [showAll, setShowAll] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  if (!data || (data.suggestions.length === 0 && data.waiting.length === 0)) return null;

  const rows = data.suggestions;
  const { shown, hidden } = foldRows(rows, showAll, 3);

  async function dismiss(items: DividendSuggestion[]) {
    setError(null);
    setBusy(items.length === 1 ? suggestionKey(items[0]) : "all");
    try {
      await api.dismissDividends(items.map((s) => ({ ticker: s.ticker, ex_date: s.ex_date })));
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="panel mt dividends-panel">
      <div className="row-split">
        <div>
        <h3>Dividends to confirm{rows.length > 0 ? ` (${rows.length})` : ""}</h3>
        <Hint>
          Once a day the app reads each holding&apos;s dividend history from Yahoo. For every
          ex-date since you bought, shares held the day before × the amount per share is a
          suggestion. It is skipped when a dividend you recorded matches it (dated up to 95 days
          after the ex-date, at 45% to 115% of the amount, so payments net of tax count). Confirm
          records it as a DIVIDEND transaction; change the amount to what you received after tax
          and the date to the payment day. Dismiss hides it for good (it stays under Dismissed).
        </Hint>
        </div>
        {rows.length > 1 && (
          <button
            type="button"
            className="ghost"
            disabled={busy !== null}
            onClick={() => {
              if (window.confirm(`Dismiss all ${rows.length} suggested dividends? They stay listed under Dismissed.`))
                void dismiss(rows);
            }}
          >
            Dismiss all
          </button>
        )}
      </div>
      {error && <ErrorNote message={error} />}
      {rows.length > 0 && (
        <div className="div-list">
          {shown.map((s) => {
            const key = suggestionKey(s);
            return (
              <div key={key} className="div-item">
                <div className="div-row">
                  <div className="div-what">
                    <strong>{s.ticker}</strong>{" "}
                    <span className="muted small">
                      ex-date {fmtDay(s.ex_date)} · {suggestionMath(s)} {s.currency} per share
                    </span>
                  </div>
                  <div className="div-amount">{fmtMoney(s.amount, s.currency)}</div>
                  <div className="div-actions">
                    <button
                      type="button"
                      className={"ghost" + (openKey === key ? " active" : "")}
                      onClick={() => setOpenKey(openKey === key ? null : key)}
                      aria-expanded={openKey === key}
                    >
                      Confirm
                    </button>
                    <button
                      type="button"
                      className="ghost"
                      disabled={busy !== null}
                      onClick={() => void dismiss([s])}
                      aria-label={`Dismiss the ${s.ticker} dividend of ${s.ex_date}`}
                    >
                      Dismiss
                    </button>
                  </div>
                </div>
                {openKey === key && (
                  <ConfirmForm
                    s={s}
                    onDone={() => {
                      setOpenKey(null);
                      onChanged();
                    }}
                    onCancel={() => setOpenKey(null)}
                  />
                )}
              </div>
            );
          })}
          {hidden > 0 && (
            <div className="tx-more">
              <button type="button" className="ghost" onClick={() => setShowAll(true)}>
                Show {hidden} more
              </button>
            </div>
          )}
        </div>
      )}
      {data.waiting.length > 0 && (
        <ul className="div-waiting muted">
          {data.waiting.map((w) => (
            <li key={`${w.ticker}|${w.reason}`}>{waitingLine(w)}</li>
          ))}
        </ul>
      )}
      <DismissedDividends data={data} onChanged={onChanged} />
    </div>
  );
}

/** The confirm form: the amount (gross by default) and the date (the
 * ex-date by default) are both the owner's to change. */
function ConfirmForm({
  s,
  onDone,
  onCancel,
}: {
  s: DividendSuggestion;
  onDone: () => void;
  onCancel: () => void;
}) {
  const today = todayLocalISO();
  const [amount, setAmount] = useState(String(s.amount));
  const [date, setDate] = useState(s.ex_date > today ? today : s.ex_date);
  const [notes, setNotes] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    const value = Number(amount);
    if (!(value > 0)) {
      setError("Type the amount you received, above 0.");
      return;
    }
    setError(null);
    setSaving(true);
    try {
      await api.confirmDividend({
        ticker: s.ticker,
        ex_date: s.ex_date,
        amount: value,
        paid_on: date,
        ...(notes.trim() ? { notes: notes.trim() } : {}),
      });
      onDone();
    } catch (err) {
      setError((err as Error).message);
      setSaving(false);
    }
  }

  return (
    <form className="div-confirm" onSubmit={submit}>
      <div className="muted small" style={{ marginBottom: 8 }}>
        Suggested: {suggestionMath(s)} = <strong>{fmtMoney(s.amount, s.currency)}</strong>, the
        gross amount before tax. If tax was withheld, type what you received. The date starts
        at the ex-date; change it to the payment day if you know it.
      </div>
      <div className="form-row">
        <Field label={`Amount received (${s.currency})`}>
          <input
            required
            type="number"
            step="any"
            min="0"
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            style={{ width: 130 }}
          />
        </Field>
        <Field label="Date">
          <input type="date" required value={date} max={today} onChange={(e) => setDate(e.target.value)} />
        </Field>
        <Field label="Notes" style={{ flex: 1, minWidth: 140 }}>
          <input
            placeholder="Optional"
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            style={{ width: "100%" }}
          />
        </Field>
        <div className="field">
          <label>&nbsp;</label>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="submit" disabled={saving}>
              {saving ? "Saving…" : "Record dividend"}
            </button>
            <button type="button" className="ghost" onClick={onCancel} disabled={saving}>
              Cancel
            </button>
          </div>
        </div>
      </div>
      {error && <ErrorNote message={error} />}
    </form>
  );
}

/** Dismissed suggestions, folded, each with Restore. */
export function DismissedDividends({
  data,
  onChanged,
}: {
  data: DividendSuggestions | null;
  onChanged: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  if (!data || data.dismissed.length === 0) return null;
  return (
    <Fold className="small div-dismissed" summary={<span className="muted">Dismissed ({data.dismissed.length})</span>}>
      {error && <ErrorNote message={error} />}
      {data.dismissed.map((s) => (
        <div key={suggestionKey(s)} className="row-split div-dismissed-row">
          <span style={{ fontSize: 13 }}>
            {s.ticker} · ex-date {s.ex_date} ·{" "}
            <span className="muted">{fmtMoney(s.amount, s.currency)}</span>
          </span>
          <button
            type="button"
            className="ghost"
            onClick={async () => {
              setError(null);
              try {
                await api.restoreDividends([{ ticker: s.ticker, ex_date: s.ex_date }]);
                onChanged();
              } catch (err) {
                setError((err as Error).message);
              }
            }}
          >
            Restore
          </button>
        </div>
      ))}
    </Fold>
  );
}
