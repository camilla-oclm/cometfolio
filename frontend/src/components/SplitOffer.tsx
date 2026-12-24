import { useState } from "react";

import { SplitOffer, SplitResult, api } from "../api/client";
import { fmtSplit } from "../format";
import { canApply, splitOfferDetail, splitOfferLine } from "../income";
import { ErrorNote } from "./ui";

/** Stage 9 (E9): a split Yahoo lists that the book may not include yet,
 * shown on the holding row: "2-for-1 on 2026-09-15 · Apply · Dismiss".
 * Apply goes through the same split endpoint as the ▸ panel's form (and
 * asks first); Dismiss hides the offer and changes no trade. Nothing is ever
 * applied without the click. */
export default function SplitOfferBox({
  offer,
  onApplied,
  onDismissed,
}: {
  offer: SplitOffer;
  onApplied: (result: SplitResult) => void;
  onDismissed: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function apply() {
    if (
      !window.confirm(
        `Apply the ${fmtSplit(offer.ratio)} of ${offer.ticker}, effective ${offer.date}? ` +
          `${offer.trades} transaction${offer.trades === 1 ? "" : "s"} before it, and the open orders, ` +
          `alerts, watchlist levels and scorecard calls of ${offer.ticker}, are rescaled and its price ` +
          "history reloaded. To undo it, apply the inverse ratio on the same date from the row's Apply split."
      )
    )
      return;
    setBusy(true);
    setError(null);
    try {
      onApplied(await api.applySplit(offer.ticker, offer.ratio, offer.date));
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  async function dismiss() {
    setBusy(true);
    setError(null);
    try {
      await api.dismissSplitOffer(offer);
      onDismissed();
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  const tone = offer.state === "offer" ? "offer" : "check";
  return (
    <div className={`split-offer ${tone}`} onClick={(e) => e.stopPropagation()}>
      <div className="split-offer-line">
        <span className="split-offer-what">
          <span aria-hidden>{offer.state === "offer" ? "✂" : "?"}</span>{" "}
          <strong>{offer.ticker}</strong> {splitOfferLine(offer)}
          {offer.state !== "offer" && <span className="muted"> · check</span>}
        </span>
        <span className="split-offer-actions">
          {canApply(offer) && (
            <button type="button" disabled={busy} onClick={() => void apply()}>
              {busy ? "Applying…" : "Apply"}
            </button>
          )}
          <button type="button" className="ghost" disabled={busy} onClick={() => void dismiss()}>
            Dismiss
          </button>
        </span>
      </div>
      <div className="muted small split-offer-detail">{splitOfferDetail(offer)}</div>
      {error && <ErrorNote message={error} />}
    </div>
  );
}
