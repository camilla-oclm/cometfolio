import { FormEvent, useEffect, useState } from "react";
import { AdviceCall, ConductReport, TodayQuote, TradeSlots, TxType, api } from "../api/client";
import { fmtNum, todayLocalISO } from "../format";
import { say } from "../savedNotes";
import { tradeLine } from "../txRules";
import { Field, ErrorNote } from "./ui";
import { fmtDay, isWaiting } from "./CallRegistry";

/* The decide/act loop on a call (2026-09-06 review WP5, decision D3): each
 * call renders as an order ticket the broker would take ("SELL 12.5 MRK @
 * market", "BUY 0.0746 CSCO limit 1,318.40"), and three buttons write the
 * answer through the paths that already exist — Placed records the resting
 * order (the scorecard reads it as acting), Filled records the transaction
 * (marks and links the order), Declined stores the investor's reason so
 * the record and the lenses learn from it. */

export type SizeKind = "weight" | "fraction" | "amount" | "shares" | "unknown";

export interface ParsedSize {
  kind: SizeKind;
  value: number | null;
  /** For amounts: the currency the symbol or code names (USD, EUR, CHF…), or "". */
  currency: string;
}

const CURRENCY_SYMBOLS: Record<string, string> = { $: "USD", "€": "EUR", "£": "GBP" };
/** ISO codes a size may name, written before the number ("~CHF 100") —
 * the same set as AMOUNT_CODES in backend services/advice.py. */
const CURRENCY_CODES = "usd|eur|gbp|chf|jpy|krw|sek|cvx|dkk|cad|aud|hkd";
/** "100", "1,200", "1.5" with an optional k for thousands ("$1.5k"). */
const NUM = "(\\d[\\d,]*(?:\\.\\d+)?)(?:\\s*(k)\\b)?";
const SYMBOL_BEFORE = new RegExp(`([$€£])\\s*~?\\s*${NUM}`);
const CODE_BEFORE = new RegExp(`\\b(${CURRENCY_CODES})\\s*~?\\s*${NUM}`);
const CODE_AFTER = new RegExp(`~?\\s*${NUM}\\s*(${CURRENCY_CODES})\\b`);
const SHARES = new RegExp(`${NUM}\\s*(?:shares?|sh)\\b`);

const sizeValue = (num: string, k: string | undefined) => Number(num.replace(/,/g, "")) * (k ? 1000 : 1);

/** The lens's sizing words as a number: "to ~8%" (a target weight), "~1/3"
 * / "half" (a fraction of the position), "~$100 staged" / "€200" (an
 * amount), "5 shares" (shares), anything else unknown; "k" is thousands.
 * shadow_book.parse_size is the backend's twin, kept in step. A bare percent
 * without "to" is left unknown — the two desks once spent two reports
 * arguing whether "~3%" meant the portfolio or the position (review U6). */
export function parseSize(size: string): ParsedSize {
  const s = size.trim().toLowerCase();
  if (!s) return { kind: "unknown", value: null, currency: "" };
  let m = s.match(/\bto\s*~?\s*(\d+(?:\.\d+)?)\s*%/);
  if (m) return { kind: "weight", value: Number(m[1]), currency: "" };
  m = s.match(SYMBOL_BEFORE);
  if (m) return { kind: "amount", value: sizeValue(m[2], m[3]), currency: CURRENCY_SYMBOLS[m[1]] };
  m = s.match(CODE_BEFORE);
  if (m) return { kind: "amount", value: sizeValue(m[2], m[3]), currency: m[1].toUpperCase() };
  m = s.match(CODE_AFTER);
  if (m) return { kind: "amount", value: sizeValue(m[1], m[2]), currency: m[3].toUpperCase() };
  m = s.match(/(\d+)\s*\/\s*(\d+)/);
  if (m && Number(m[2]) > 0) return { kind: "fraction", value: Number(m[1]) / Number(m[2]), currency: "" };
  if (/\b(a\s+)?half\b/.test(s)) return { kind: "fraction", value: 0.5, currency: "" };
  if (/\btwo[- ]thirds?\b/.test(s)) return { kind: "fraction", value: 2 / 3, currency: "" };
  if (/\b(a\s+)?third\b/.test(s)) return { kind: "fraction", value: 1 / 3, currency: "" };
  if (/\bthree[- ]quarters?\b/.test(s)) return { kind: "fraction", value: 0.75, currency: "" };
  if (/\b(a\s+)?quarter\b/.test(s)) return { kind: "fraction", value: 0.25, currency: "" };
  if (/\b(full|fully|entire|entirely|whole|completely|all)\b/.test(s)) return { kind: "fraction", value: 1, currency: "" };
  m = s.match(SHARES);
  if (m) return { kind: "shares", value: sizeValue(m[1], m[2]), currency: "" };
  return { kind: "unknown", value: null, currency: "" };
}

/** The size names a part of the position, not all of it
 * (shadow_book.partial_size on the backend). */
export function isPartialSize(size: ParsedSize): boolean {
  if (size.value == null) return false;
  return size.kind === "fraction" ? size.value < 1 : size.value > 0;
}

export interface OrderTicket {
  side: "BUY" | "SELL";
  order_type: "limit" | "market";
  /** Proposed shares (fractional allowed); null when the size can't be
   * turned into shares from what the row knows. */
  quantity: number | null;
  /** The call's anchor in the quote's unit, when it has one. */
  limit_price: number | null;
  /** "SELL 12.5 MRK @ market" — the line to copy into the broker. */
  text: string;
  /** How the quantity was derived (or why it wasn't). */
  hint: string;
}

/** Shares with up to four decimals (fractional brokers), no trailing noise. */
export function fmtQty(q: number): string {
  return q.toLocaleString("en-US", { maximumFractionDigits: 4 });
}

/** A call as the order the broker would take, from the call's own words
 * and the position behind it. The anchor level becomes the limit price;
 * a call without one goes at market. */
export function orderTicket(call: AdviceCall, quote?: TodayQuote): OrderTicket {
  const side: "BUY" | "SELL" = call.action === "buy" ? "BUY" : "SELL";
  const price = quote?.price ?? null;
  // In the quote's currency: the API turns pence into pounds on both.
  const level = call.level ?? null;
  const size = parseSize(call.size_hint);
  const held = quote?.held_qty ?? null;
  const weight = quote?.weight_pct ?? null;
  // An amount sizes an order only in the currency the price is in.
  const sameCurrency = !size.currency || !quote?.currency || size.currency === quote.currency;
  const convertFirst = `${call.size_hint.trim()} — the quote is in ${quote?.currency}; convert before sizing`;
  let quantity: number | null = null;
  let hint = "";
  if (side === "SELL") {
    if (held == null) {
      hint = "position not found in the trade log";
    } else if ((call.action === "exit" && !isPartialSize(size)) || (size.kind === "fraction" && size.value === 1)) {
      // An exit stored with a partial size ("sell down to 5%" read as an exit,
      // until 2026-12-22) sells the stated part.
      quantity = held;
      hint = `you hold ${fmtQty(held)} · full position`;
    } else if (size.kind === "weight" && size.value != null && weight != null) {
      // Selling also shrinks the total the weight is measured on, so the sale
      // solves (value - sold) / (total - sold) = target.
      quantity = size.value < weight ? (held * (weight - size.value)) / (weight * (1 - size.value / 100)) : 0;
      hint =
        quantity > 0
          ? `you hold ${fmtQty(held)} (${weight.toFixed(1)}% of your holdings) · to ${size.value}% ≈ sell ${fmtQty(quantity)}`
          : `you hold ${fmtQty(held)} (${weight.toFixed(1)}% of your holdings) — already at or under ${size.value}%`;
      if (quantity <= 0) quantity = null;
    } else if (size.kind === "fraction" && size.value != null) {
      quantity = held * size.value;
      hint = `you hold ${fmtQty(held)} · ${call.size_hint.trim()} ≈ ${fmtQty(quantity)}`;
    } else if (size.kind === "amount" && price && !sameCurrency) {
      hint = `you hold ${fmtQty(held)} · ${convertFirst}`;
    } else if (size.kind === "amount" && size.value != null && price) {
      quantity = Math.min(held, size.value / price);
      hint = `${call.size_hint.trim()} at ${fmtNum(price)} ≈ ${fmtQty(quantity)} of the ${fmtQty(held)} held`;
    } else if (size.kind === "shares" && size.value != null) {
      quantity = Math.min(held, size.value);
      hint = `you hold ${fmtQty(held)}`;
    } else {
      hint = `you hold ${fmtQty(held)} — size the trim yourself (${call.size_hint.trim() || "no size stated"})`;
    }
  } else if (size.kind === "amount" && size.value != null) {
    if (price && sameCurrency) {
      quantity = size.value / price;
      hint = `${call.size_hint.trim()} at ${fmtNum(price)} ≈ ${fmtQty(quantity)} shares`;
    } else {
      hint = price
        ? convertFirst
        : `${call.size_hint.trim()} — no live price to size against`;
    }
  } else if (size.kind === "shares" && size.value != null) {
    quantity = size.value;
    hint = call.size_hint.trim();
  } else {
    hint = call.size_hint.trim() ? `${call.size_hint.trim()} — size it yourself` : "no size stated";
  }
  if (quantity != null) quantity = Math.round(quantity * 10000) / 10000;
  const qtyText =
    quantity != null
      ? `${fmtQty(quantity)} ${call.ticker}`
      : size.kind === "amount" && size.value != null
        ? `${call.ticker} for ${call.size_hint.trim()}`
        : call.ticker;
  const at = level != null ? `limit ${fmtNum(level)}` : "@ market";
  return {
    side,
    order_type: level != null ? "limit" : "market",
    quantity,
    limit_price: level,
    text: `${side} ${qtyText} ${at}`,
    hint,
  };
}

/** The share a call asks for is already there: "trim to 10%" on a position of
 * 8%, "buy to 20%" on one of 22%. Null while there is something to do. */
export function alreadyMet(call: AdviceCall, quote?: TodayQuote): { text: string; hint: string } | null {
  const size = parseSize(call.size_hint);
  const weight = quote?.weight_pct;
  if (size.kind !== "weight" || size.value == null || weight == null) return null;
  const met = call.action === "buy" ? weight >= size.value : weight <= size.value;
  if (!met) return null;
  return {
    text: `already at ${weight.toFixed(1)}%`,
    hint: `${call.ticker} is ${weight.toFixed(1)}% of your holdings, so there is nothing left to do for "${call.size_hint.trim()}"`,
  };
}

/** "Trade slots: 3 of 12 used · 1 resting · 8 free · renews 20 Sep". */
export function TradeSlotsChip({ slots }: { slots: TradeSlots | null | undefined }) {
  if (!slots) return null;
  const tone = slots.remaining === 0 ? "closed" : slots.remaining <= 2 ? "urgent" : "open";
  return (
    <span
      className={`today-status ${tone}`}
      title={`Commission-free trades this allowance period (since ${fmtDay(slots.period_start)}): ${slots.used} used by recorded trades${slots.resting ? `, ${slots.resting} resting order${slots.resting === 1 ? "" : "s"} would use one more each on filling` : ""}; the allowance renews on ${fmtDay(slots.renews_on)}. Set the budget in Settings.`}
    >
      Free trades: {slots.used} of {slots.budget} used
      {slots.resting > 0 && ` · ${slots.resting} waiting`} · {slots.remaining} free · renews{" "}
      {fmtDay(slots.renews_on)}
    </span>
  );
}

/** What this trade would trigger in the live conduct checks (WP6): the
 * name's next-trade flags for a buy, plus the soft-minimum check on the
 * ticket's amount when the quote is in the base currency. */
export function conductFlags(
  report: ConductReport | null,
  ticker: string,
  side: "BUY" | "SELL",
  amount: number,
  currency: string | undefined
): string[] {
  if (!report || side !== "BUY") return [];
  const flags = [...(report.next_trade_flags[ticker] ?? [])];
  if (report.min_trade_amount && currency && currency === report.currency && amount > 0 && amount < report.min_trade_amount) {
    flags.push(
      `${fmtNum(amount)} ${currency} is under your ${report.min_trade_amount.toLocaleString("en-US")} ${currency} soft minimum`
    );
  }
  return flags;
}

export const DECLINE_REASONS = [
  "not now",
  "disagree with the case",
  "waiting for the event",
  "position is fine as is",
  "too small to use a free trade",
];

export type ActMode = "placed" | "filled" | "declined" | "disputed";

/** The inline form under a call row: record the order (Placed), the trade
 * (Filled), the reason (Declined) or the disagreement (Dispute — the call
 * stays open and the next Moves report must answer, WP5b). `onDone` fires
 * after a successful write so the registry refetches. */
export function ActForm({
  call,
  quote,
  mode,
  onDone,
  onCancel,
}: {
  call: AdviceCall;
  quote?: TodayQuote;
  mode: ActMode;
  onDone: () => void;
  onCancel: () => void;
}) {
  const ticket = orderTicket(call, quote);
  const met = alreadyMet(call, quote);
  const today = todayLocalISO();
  const waiting = isWaiting(call, today);
  const suggested = !met && !waiting;
  const [orderType, setOrderType] = useState<"limit" | "stop" | "market">(ticket.order_type);
  const [quantity, setQuantity] = useState(ticket.quantity != null ? String(ticket.quantity) : "");
  const [limitPrice, setLimitPrice] = useState(ticket.limit_price != null ? String(ticket.limit_price) : "");
  const [price, setPrice] = useState("");
  const [fees, setFees] = useState("");
  const [day, setDay] = useState(today);
  const [reason, setReason] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const note = `advisor call: ${call.ticker} ${call.action}${call.size_hint ? ` ${call.size_hint}` : ""}`;
  // The live conduct checks, fetched once per form for a trade write.
  const [conduct, setConduct] = useState<ConductReport | null>(null);
  useEffect(() => {
    if (mode !== "placed" && mode !== "filled") return;
    let cancelled = false;
    api
      .conduct()
      .then((r) => {
        if (!cancelled) setConduct(r);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [mode, call.id]);
  const flags =
    mode === "placed" || mode === "filled"
      ? conductFlags(conduct, call.ticker, ticket.side, Number(quantity) * (quote?.price ?? 0), quote?.currency)
      : [];

  // A different call or mode under the same row: start the form afresh.
  useEffect(() => {
    setOrderType(ticket.order_type);
    setQuantity(ticket.quantity != null ? String(ticket.quantity) : "");
    setLimitPrice(ticket.limit_price != null ? String(ticket.limit_price) : "");
    setPrice("");
    setFees("");
    setReason("");
    setError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [call.id, mode]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      if (mode === "placed") {
        await api.createOrder({
          ticker: call.ticker,
          side: ticket.side,
          order_type: orderType,
          quantity: Number(quantity),
          limit_price: orderType === "market" ? null : Number(limitPrice),
          placed_at: day,
          notes: note,
          advice_call_id: call.id,
        });
        say(`Order recorded for ${call.ticker}. It is under Open orders on Portfolio.`);
      } else if (mode === "filled") {
        await api.createTransaction({
          ticker: call.ticker,
          type: ticket.side as TxType,
          date: day,
          quantity: Number(quantity),
          price: Number(price),
          fees: fees ? Number(fees) : 0,
          notes: note,
          // The link the scorecard honors whatever the trade date (2026-09-10):
          // a fill dated before the report that caught up with it still counts.
          advice_call_id: call.id,
          ...(call.order_id != null ? { order_id: call.order_id } : {}),
        });
        say(
          "Added: " +
            tradeLine({ type: ticket.side as TxType, ticker: call.ticker, quantity: Number(quantity), price: Number(price), date: day }) +
            ". The adviser's row is answered and leaves the list.",
        );
      } else if (mode === "disputed") {
        await api.disputeCall(call.id, reason);
        say(`Your objection on ${call.ticker} is saved. The next Moves report answers it.`);
      } else {
        await api.declineCall(call.id, reason);
        say(`Declined: ${call.ticker}. The row leaves the list.`);
      }
      onDone();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const stop = (e: { stopPropagation: () => void }) => e.stopPropagation();

  return (
    <form className="act-form" onSubmit={submit} onClick={stop}>
      {met && <div style={{ marginBottom: 6 }}>{met.hint}.</div>}
      {(mode === "placed" || mode === "filled") && (waiting || call.conditional) && (
        <div style={{ marginBottom: 6 }}>
          {waiting && call.waits_for
            ? `The adviser waits for ${fmtDay(call.waits_for)}: this is no order yet.`
            : "Check the condition first."}
        </div>
      )}
      <div className="muted small" style={{ marginBottom: 6 }}>
        {mode === "placed" && (
          <>
            Record the order you gave your broker. It goes to <strong>Open orders</strong> on Portfolio, and
            counts as done once it fills.
            {suggested && (
              <>
                {" "}
                Suggested order: <strong>{ticket.text}</strong>
                {ticket.hint && <> · {ticket.hint}</>}
              </>
            )}
          </>
        )}
        {mode === "filled" && (
          <>
            Record the trade, with the price from your broker&apos;s confirmation. Your holdings follow
            {call.order_id != null ? ", and the open order is marked filled" : ""}.
            {suggested && (
              <>
                {" "}
                Suggested order: <strong>{ticket.text}</strong>
                {ticket.hint && <> · {ticket.hint}</>}
              </>
            )}
          </>
        )}
        {mode === "declined" && (
          <>
            Say why. The adviser reads your reason and does not repeat this unless something changes: a price
            move of 10% or more, a turn in the news, new results, or the price it was waiting for.
          </>
        )}
        {mode === "disputed" && (
          <>
            Say what you disagree with. The next Moves report must answer: keep the suggestion and say why,
            change the amount, or take it back. Until then it stays open.
          </>
        )}
      </div>
      {flags.length > 0 && (
        <div className="conduct-flag" title="From the live conduct checks on your trade log (Portfolio → Conduct) — a habit you asked to be told about, not a block">
          {flags.join(" · ")}
        </div>
      )}
      {mode === "declined" || mode === "disputed" ? (
        <>
          {mode === "declined" && (
            <div className="form-row" style={{ gap: 6, flexWrap: "wrap" }}>
              {DECLINE_REASONS.map((r) => (
                <button
                  key={r}
                  type="button"
                  className={`ghost${reason === r ? " active" : ""}`}
                  onClick={() => setReason(r)}
                >
                  {r}
                </button>
              ))}
            </div>
          )}
          <div className="form-row" style={{ marginTop: 6 }}>
            <Field label={mode === "declined" ? "Reason" : "Why you disagree"} style={{ flex: 1, minWidth: 200 }}>
              <input
                autoFocus
                required
                maxLength={mode === "declined" ? 300 : 500}
                placeholder={
                  mode === "declined"
                    ? "in your own words — e.g. waiting for the 10-Q"
                    : "in your own words — e.g. the 10-Q is the tell, not the cash burn"
                }
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </Field>
            <button type="submit" disabled={saving || !reason.trim()}>
              {saving ? "Saving…" : mode === "declined" ? "Decline" : "Send"}
            </button>
            <button type="button" className="ghost" onClick={onCancel}>
              Cancel
            </button>
          </div>
        </>
      ) : (
        <div className="form-row">
          {mode === "placed" && (
            <Field label="Type">
              <select
                value={orderType}
                onChange={(e) => setOrderType(e.target.value as "limit" | "stop" | "market")}
              >
                <option value="limit">Limit</option>
                <option value="stop">Stop</option>
                <option value="market">Market</option>
              </select>
            </Field>
          )}
          <Field label="Quantity">
            <input
              required
              type="number"
              step="any"
              min="0"
              value={quantity}
              onChange={(e) => setQuantity(e.target.value)}
              style={{ width: 110 }}
            />
          </Field>
          {mode === "placed" && orderType !== "market" && (
            <Field label={orderType === "stop" ? "Stop price" : "Limit price"}>
              <input
                required
                type="number"
                step="any"
                min="0"
                value={limitPrice}
                onChange={(e) => setLimitPrice(e.target.value)}
                style={{ width: 120 }}
              />
            </Field>
          )}
          {mode === "filled" && (
            <>
              <Field label={<>Fill price{quote?.price != null ? ` (last ${fmtNum(quote.price)})` : ""}</>}>
                <input
                  required
                  autoFocus
                  type="number"
                  step="any"
                  min="0"
                  placeholder="from the confirmation"
                  value={price}
                  onChange={(e) => setPrice(e.target.value)}
                  style={{ width: 130 }}
                />
              </Field>
              <Field label="Fees">
                <input
                  type="number"
                  step="any"
                  min="0"
                  placeholder="0"
                  value={fees}
                  onChange={(e) => setFees(e.target.value)}
                  style={{ width: 80 }}
                />
              </Field>
            </>
          )}
          <Field label={mode === "placed" ? "Placed on" : "Trade date"}>
            <input type="date" value={day} max={today} onChange={(e) => setDay(e.target.value)} />
          </Field>
          <button type="submit" disabled={saving}>
            {saving ? "Saving…" : mode === "placed" ? "Record order" : "Record fill"}
          </button>
          <button type="button" className="ghost" onClick={onCancel}>
            Cancel
          </button>
        </div>
      )}
      {error && <ErrorNote message={error} />}
    </form>
  );
}
