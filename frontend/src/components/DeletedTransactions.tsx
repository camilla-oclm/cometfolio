import { useState } from "react";
import { api, Transaction } from "../api/client";
import { browserStorage } from "../columnChoice";
import { deletedTransactions, forgetDeleted, restorable } from "../deletedTransactions";
import { say } from "../savedNotes";
import { tradeLine } from "../txRules";
import { ErrorNote, Fold } from "./ui";

/** Under the Transactions list: what was deleted in this browser, to put back
 * once its Undo has gone. A restored trade is a new row with the same words
 * and figures. */
export default function DeletedTransactions({ log, onRestored }: { log: Transaction[]; onRestored: () => void }) {
  const [busy, setBusy] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const rows = restorable(deletedTransactions(browserStorage()), log);
  if (rows.length === 0) return null;

  async function restore(t: Transaction) {
    setBusy(t.id);
    setError(null);
    try {
      await api.createTransaction({
        ticker: t.ticker,
        type: t.type,
        date: t.date,
        quantity: t.quantity,
        price: t.price,
        fees: t.fees,
        notes: t.notes,
        allow_oversell: true, // it was in the log like this
        ...(t.advice_call_id != null ? { advice_call_id: t.advice_call_id } : {}),
      });
      forgetDeleted(browserStorage(), t);
      say(`Restored: ${tradeLine(t)}.`);
      onRestored();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <Fold summary={`Recently deleted (${rows.length})`} className="small">
      {error && <ErrorNote message={error} />}
      <ul className="deleted-tx">
        {rows.map((t) => (
          <li key={`${t.id}-${t.created_at}`}>
            <span>{tradeLine(t)}</span>
            <button type="button" className="ghost" disabled={busy !== null} onClick={() => void restore(t)}>
              {busy === t.id ? "Restoring…" : "Restore"}
            </button>
          </li>
        ))}
      </ul>
      <div className="muted" style={{ fontSize: 12 }}>
        Kept in this browser only, the last 20.
      </div>
    </Fold>
  );
}
