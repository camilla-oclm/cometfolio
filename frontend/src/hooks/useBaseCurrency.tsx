import { ReactNode, useState } from "react";
import { api } from "../api/client";
import { baseChangeMessage } from "../cashLedger";

/** Changing the base currency waits for a yes (A8): what is not converted is
 * named first. `ask` starts it, `dialog` is what to draw. */
export default function useBaseCurrency(current: string): { ask: (to: string) => Promise<void>; dialog: ReactNode } {
  const [pending, setPending] = useState<{ to: string; message: string } | null>(null);

  async function ask(to: string) {
    if (to === current) return;
    let items: { key: string; label: string; value: number }[] = [];
    try {
      items = (await api.baseCurrencyImpact()).items;
    } catch {
      // The list is only for the message; ask anyway.
    }
    setPending({ to, message: baseChangeMessage(current, to, items) });
  }

  async function change(to: string) {
    try {
      await api.updateSettings({ base_currency: to });
    } finally {
      // Every page's money values depend on the base currency — a full reload
      // refreshes them all consistently. Reload even on failure so it re-reads
      // the actual (unchanged) base and the select can't be left showing a
      // currency the figures aren't in.
      window.location.reload();
    }
  }

  const dialog = pending && (
    <div className="modal-backdrop" onClick={() => setPending(null)}>
      <div
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-label="Change the base currency"
        onClick={(e) => e.stopPropagation()}
      >
        <p>{pending.message}</p>
        <div className="modal-actions">
          <button type="button" className="ghost" onClick={() => setPending(null)}>
            Keep {current}
          </button>
          <button type="button" onClick={() => change(pending.to)}>
            Change to {pending.to}
          </button>
        </div>
      </div>
    </div>
  );
  return { ask, dialog };
}
