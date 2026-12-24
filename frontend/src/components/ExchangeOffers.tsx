import { useState } from "react";

import { PairCandidate, api } from "../api/client";
import { pairOfferGap, pairOfferRows } from "../cashLedger";

const offerKey = (c: PairCandidate) => `${c.withdrawal_id}-${c.deposit_id}`;

/** Old rows that look like one exchange (stage 3, E8): a withdrawal in one
 * currency and a deposit in another on one day, paired one to one by the
 * server. "These were an exchange" joins them; Dismiss stops offering that
 * pair (remembered on the server) and leaves both rows as they are. */
export default function ExchangeOffers({
  offers,
  onChanged,
  onError,
}: {
  offers: PairCandidate[];
  onChanged: () => void;
  onError: (message: string | null) => void;
}) {
  const [busy, setBusy] = useState<string | null>(null);
  if (offers.length === 0) return null;

  async function act(c: PairCandidate, how: "pair" | "dismiss") {
    setBusy(offerKey(c));
    try {
      if (how === "pair") await api.pairCashFlows(c.withdrawal_id, c.deposit_id);
      else await api.dismissPairCandidate(c.withdrawal_id, c.deposit_id);
      onError(null);
      onChanged();
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="pair-offers">
      {offers.map((c) => {
        const key = offerKey(c);
        const rows = pairOfferRows(c);
        const gap = pairOfferGap(c);
        return (
          <div key={key} className="pair-offer">
            <span>
              {c.date}: {rows}, same day{gap ? `, ${gap}` : ""}. Is this one exchange?
            </span>
            <span className="pair-offer-actions">
              <button type="button" className="ghost" disabled={busy === key} onClick={() => void act(c, "pair")}>
                These were an exchange
              </button>
              <button
                type="button"
                className="ghost"
                disabled={busy === key}
                aria-label={`Dismiss: ${rows} on ${c.date} are not one exchange`}
                onClick={() => void act(c, "dismiss")}
              >
                Dismiss
              </button>
            </span>
          </div>
        );
      })}
    </div>
  );
}
