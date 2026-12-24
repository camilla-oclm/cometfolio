import { useMemo, useState } from "react";
import { Transaction } from "../api/client";
import { fmtDay, fmtMoney, fmtNum, fmtPct, toneColor } from "../format";
import Icon from "./Icons";
import TransactionForm from "./TransactionForm";

/** Rows shown before "Show all". */
export const HOLDING_TX_SHOWN = 5;

/** One ticker's rows, newest first (the later entry first within a day). */
export function transactionsOf(rows: Transaction[], ticker: string): Transaction[] {
  return rows
    .filter((t) => t.ticker === ticker)
    .sort((a, b) => b.date.localeCompare(a.date) || b.id - a.id);
}

const TYPE_TONE: Record<string, string> = { BUY: "bullish", SELL: "bearish" };

/** A holding's own transactions, in its open row on the Portfolio page: the
 * list, and the form to add or edit one without leaving the row. */
export default function HoldingTransactions({
  ticker,
  transactions,
  onSaved,
  onDelete,
}: {
  ticker: string;
  /** The whole log, or null while it loads. */
  transactions: Transaction[] | null;
  onSaved: () => void;
  onDelete: (t: Transaction) => void;
}) {
  const rows = useMemo(() => transactionsOf(transactions ?? [], ticker), [transactions, ticker]);
  const [form, setForm] = useState<"new" | Transaction | null>(null);
  const [all, setAll] = useState(false);
  const shown = all ? rows : rows.slice(0, HOLDING_TX_SHOWN);
  const editing = form !== null && form !== "new" ? form : null;

  return (
    <section className="holding-tx" aria-label={`Transactions of ${ticker}`}>
      <div className="row-split">
        <h4>Transactions{rows.length > 0 && ` (${rows.length})`}</h4>
        {form !== "new" && (
          <button type="button" className="ghost" onClick={() => setForm("new")}>
            Add transaction
          </button>
        )}
      </div>

      {form !== null && (
        <div className="holding-tx-form">
          <TransactionForm
            key={editing?.id ?? "new"}
            initial={editing}
            forTicker={ticker}
            onSaved={() => {
              setForm(null);
              onSaved();
            }}
            onCancel={() => setForm(null)}
          />
        </div>
      )}

      {transactions === null ? (
        <div className="muted small">Loading…</div>
      ) : (
        <ul className="holding-tx-list">
          {shown.map((t) => (
            <li key={t.id} className={editing?.id === t.id ? "editing" : undefined}>
              <span className="when">{fmtDay(t.date)}</span>
              <span className={`badge ${TYPE_TONE[t.type] ?? "neutral"}`}>{t.type}</span>
              <span className="what muted" title={t.notes || undefined}>
                {t.type === "DIVIDEND"
                  ? t.notes || "cash received"
                  : `${fmtNum(t.quantity, 4)} × ${fmtMoney(t.price, t.currency)}`}
                {t.oversold_by != null && (
                  <span
                    className="oversold-flag"
                    title={`Sells ${fmtNum(t.oversold_by, 4)} more than the position recorded at that point: are earlier buys missing from the log?`}
                  >
                    {" "}
                    oversold
                  </span>
                )}
              </span>
              <span className="amount">
                {fmtMoney(t.type === "DIVIDEND" ? t.price : t.quantity * t.price, t.currency)}
              </span>
              <span className="result">
                {t.realized_pnl != null ? (
                  <span
                    style={{ color: toneColor(t.realized_pnl) }}
                    title="This sale's realized P&L against the average cost it removed"
                  >
                    {fmtMoney(t.realized_pnl, t.currency)}
                  </span>
                ) : t.since_pct != null ? (
                  <span
                    style={{ color: toneColor(t.since_pct) }}
                    title="Price move from this purchase to the last stored close"
                  >
                    {fmtPct(t.since_pct)}
                  </span>
                ) : null}
              </span>
              <span className="acts">
                <button
                  type="button"
                  className="danger"
                  title="Edit transaction"
                  aria-label={`Edit the ${t.type} of ${t.ticker} on ${t.date}`}
                  onClick={() => setForm(t)}
                >
                  <Icon name="edit" inline />
                </button>
                <button
                  type="button"
                  className="danger"
                  title="Delete transaction"
                  aria-label={`Delete the ${t.type} of ${t.ticker} on ${t.date}`}
                  onClick={() => {
                    if (editing?.id === t.id) setForm(null);
                    onDelete(t);
                  }}
                >
                  <Icon name="close" inline />
                </button>
              </span>
            </li>
          ))}
        </ul>
      )}
      {rows.length > HOLDING_TX_SHOWN && (
        <button type="button" className="linklike small" onClick={() => setAll((v) => !v)}>
          {all ? "Show fewer" : `Show all ${rows.length}`}
        </button>
      )}
    </section>
  );
}
