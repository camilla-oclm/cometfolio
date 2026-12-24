import { FormEvent, useEffect, useRef, useState } from "react";
import { api, SymbolCheck, Transaction, TxType } from "../api/client";
import { todayLocalISO } from "../format";
import { say } from "../savedNotes";
import {
  isOversellError,
  isVeryOldDate,
  isWholeDate,
  pastCloseHint,
  pastCloseSplitNote,
  tradeLine,
} from "../txRules";
import TickerInput from "./TickerInput";
import { ErrorNote, Field } from "./ui";

/** Yahoo slow or down must not hold up a trade for ever: past this it is saved as typed. */
const CHECK_MS = 12_000;

/** Record or edit one trade, dividend or grant (the Portfolio page's own form
 * and the one in a holding's details). */
export default function TransactionForm({
  initial,
  draft,
  forTicker,
  onSaved,
  onCancel,
}: {
  initial?: Transaction | null;
  /** Prefill for a NEW transaction (no id — still creates): the ✓-filled
   * order handing over its ticker/side/quantity. Price stays empty on
   * purpose — the real fill comes from the broker confirmation. */
  draft?: (Partial<Transaction> & { orderId?: number }) | null;
  /** The form belongs to this ticker (a holding's own panel): no ticker field. */
  forTicker?: string;
  onSaved: () => void;
  onCancel?: () => void;
}) {
  const today = todayLocalISO();
  const seed = initial ?? draft;
  const [ticker, setTicker] = useState(seed?.ticker ?? forTicker ?? "");
  const [type, setType] = useState<TxType>(seed?.type ?? "BUY");
  const [date, setDate] = useState(initial?.date ?? today);
  const [quantity, setQuantity] = useState(seed?.quantity != null ? String(seed.quantity) : "");
  const [price, setPrice] = useState(initial ? String(initial.price) : "");
  const [fees, setFees] = useState(initial && initial.fees ? String(initial.fees) : "");
  const [notes, setNotes] = useState(seed?.notes ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [quoteHint, setQuoteHint] = useState<string | null>(null);
  // Which side of a later split the day's closing price is on, when there is one.
  const [splitNote, setSplitNote] = useState<string | null>(null);
  // The API refused a SELL larger than the position held that day: offer the
  // explicit "record it anyway" tick (earlier buys missing from the log).
  const [oversellRefused, setOversellRefused] = useState(false);
  const [allowOversell, setAllowOversell] = useState(false);
  // Changing what the sale is invalidates the earlier answer and the tick.
  useEffect(() => {
    setOversellRefused(false);
    setAllowOversell(false);
  }, [ticker, type, date, quantity]);
  // A name nobody quotes ("APPLE") would be worth nothing: said before saving,
  // with what was probably meant.
  const [unknown, setUnknown] = useState<SymbolCheck | null>(null);
  const [allowUnknown, setAllowUnknown] = useState(false);
  useEffect(() => {
    setUnknown(null);
    setAllowUnknown(false);
  }, [ticker]);
  // Asked once per symbol, as soon as it is typed, so the answer is there on Add.
  const asked = useRef<{ symbol: string; answer: Promise<SymbolCheck | null> } | null>(null);
  const askAbout = (symbol: string) => {
    if (asked.current?.symbol !== symbol)
      asked.current = { symbol, answer: api.checkTicker(symbol).catch(() => null) };
    return asked.current.answer;
  };
  // Don't overwrite a price the user typed (or an existing transaction's price).
  const priceTouched = useRef(!!initial);
  // In a ✓-fill draft the price must STAY empty — the execution price comes
  // from the broker confirmation, and a plausible live quote silently
  // prefilled here is exactly the wrong-cost-basis trap the empty field
  // exists to prevent. The quote still shows as a hint, never as a value.
  const isDraftFill = !!draft && !initial;

  const isDividend = type === "DIVIDEND";

  // Prefill the price once a ticker is entered: the market price for a trade
  // of today, the closing price of its day for an earlier one.
  useEffect(() => {
    const t = ticker.trim().toUpperCase();
    // A price nobody typed was quoted for the ticker, type and day before this
    // change: a share price left under "Total amount", or under another
    // name, would be saved as if it were meant (2026-12-22 review).
    if (!priceTouched.current) setPrice("");
    setQuoteHint(null);
    setSplitNote(null);
    if (!t || isDividend || !isWholeDate(date)) return;
    // A slow answer for what was in the field before is dropped.
    let stale = false;
    const timer = setTimeout(async () => {
      if (!forTicker && t !== seed?.ticker) void askAbout(t);
      try {
        let found: number | null;
        if (date >= today) {
          const q = await api.quote(t);
          if (stale || q.price == null) return;
          found = q.price;
          setQuoteHint(`now ${q.price} ${q.currency}`);
        } else {
          const c = await api.pastClose(t, date);
          if (stale) return;
          found = c.price;
          setQuoteHint(pastCloseHint(c));
          setSplitNote(pastCloseSplitNote(c));
          if (found == null) return;
        }
        // Only prefill an empty or untouched field, and via the functional
        // updater so we read the current price (not a stale closure) — never
        // clobber an execution price the user typed.
        if (!isDraftFill) {
          setPrice((p) => (!priceTouched.current || p === "" ? String(found) : p));
        }
      } catch {
        // No quote, no hint: the price is typed by hand.
      }
    }, 600);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ticker, isDividend, date]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    // A date decades back is nearly always a typo (2005 for 2025).
    if (
      isVeryOldDate(date, today) &&
      !window.confirm(`The date ${date} is more than 20 years ago. Save it anyway?`)
    ) {
      return;
    }
    setSaving(true);
    try {
      const symbol = ticker.trim().toUpperCase();
      if (!forTicker && symbol !== seed?.ticker && !allowUnknown) {
        const check = await Promise.race([
          askAbout(symbol),
          new Promise<null>((done) => setTimeout(() => done(null), CHECK_MS)),
        ]);
        if (check?.known === false) {
          setUnknown(check);
          return;
        }
      }
      const payload = {
        ticker: symbol,
        type,
        date,
        quantity: isDividend ? 0 : Number(quantity),
        // Fees are hidden for a dividend; don't submit a stale value left over
        // from a prior BUY/SELL selection.
        price: Number(price),
        fees: isDividend ? 0 : fees ? Number(fees) : 0,
        notes,
        // A fill draft names the order it executes — the backend links
        // exactly that one instead of guessing from ticker+side.
        ...(!initial && draft ? { order_id: draft.orderId } : {}),
        ...(type === "SELL" && allowOversell ? { allow_oversell: true } : {}),
      };
      if (initial) {
        await api.updateTransaction(initial.id, payload);
      } else {
        await api.createTransaction(payload);
        setTicker(forTicker ?? "");
        setQuantity("");
        setPrice("");
        setFees("");
        setNotes("");
        priceTouched.current = false;
      }
      say(`${initial ? "Saved" : "Added"}: ${tradeLine(payload)}.`);
      onSaved();
    } catch (err) {
      const message = (err as Error).message;
      setError(message);
      if (isOversellError(message)) setOversellRefused(true);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={submit}>
      <div className="form-row">
        {!forTicker && (
          <Field label="Ticker">
            <TickerInput
              required
              placeholder="e.g. AAPL, VUSA.L, BTC-USD"
              value={ticker}
              onChange={setTicker}
              width={160}
            />
          </Field>
        )}
        <Field label="Type">
          <select value={type} onChange={(e) => setType(e.target.value as TxType)}>
            <option value="BUY">Buy</option>
            <option value="SELL">Sell</option>
            <option value="DIVIDEND">Dividend</option>
            <option value="RSU">RSU (stock grant)</option>
          </select>
        </Field>
        <Field label="Date">
          <input type="date" required value={date} max={today} onChange={(e) => setDate(e.target.value)} />
        </Field>
        {!isDividend && (
          <Field label="Quantity">
            <input
              required
              type="number"
              step="any"
              min="0"
              placeholder="Shares"
              value={quantity}
              onChange={(e) => setQuantity(e.target.value)}
              style={{ width: 110 }}
            />
          </Field>
        )}
        <Field label={<>{isDividend
              ? "Total amount"
              : type === "RSU"
                ? "Vest price per share"
                : "Price per share"}
            {quoteHint && <span style={{ textTransform: "none" }}> · {quoteHint}</span>}</>}>
          <input
            required
            type="number"
            step="any"
            min="0"
            placeholder={
              isDividend
                ? "Cash received"
                : type === "RSU"
                  ? "Market price at vest"
                  : "Execution price"
            }
            value={price}
            onChange={(e) => {
              setPrice(e.target.value);
              // An emptied field is the quote's to fill again.
              priceTouched.current = e.target.value !== "";
            }}
            style={{ width: 130 }}
          />
        </Field>
        {!isDividend && (
          <Field label="Fees">
            <input
              type="number"
              step="any"
              min="0"
              placeholder="0"
              value={fees}
              onChange={(e) => setFees(e.target.value)}
              style={{ width: 90 }}
            />
          </Field>
        )}
        <Field label="Notes" style={{ flex: 1, minWidth: 140 }}>
          <input placeholder="Optional" value={notes} onChange={(e) => setNotes(e.target.value)} />
        </Field>
        <button type="submit" disabled={saving}>
          {saving ? "Saving…" : initial ? "Save changes" : "Add"}
        </button>
        {onCancel && (
          <button type="button" className="ghost" onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
      {splitNote && (
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
          {splitNote}
        </div>
      )}
      {error && <ErrorNote message={error} />}
      {unknown && (
        <div className="error-note" role="alert">
          {unknown.ticker} is not a ticker with a price, so it would count as worth nothing. Use the
          exchange&apos;s symbol, not the company&apos;s name.
          {unknown.suggestions.length > 0 && (
            <div className="ticker-offers">
              Did you mean
              {unknown.suggestions.map((s) => (
                <button key={s.symbol} type="button" className="ghost" onClick={() => setTicker(s.symbol)}>
                  <b>{s.symbol}</b> {s.name}
                </button>
              ))}
            </div>
          )}
          <label style={{ display: "block", marginTop: 8 }}>
            <input type="checkbox" checked={allowUnknown} onChange={(e) => setAllowUnknown(e.target.checked)} />{" "}
            Record {unknown.ticker} anyway (a share that is no longer traded)
          </label>
        </div>
      )}
      {oversellRefused && (
        <label style={{ display: "block", marginTop: 8 }}>
          <input
            type="checkbox"
            checked={allowOversell}
            onChange={(e) => setAllowOversell(e.target.checked)}
          />{" "}
          Record it anyway (earlier buys are missing from the log)
        </label>
      )}
    </form>
  );
}
