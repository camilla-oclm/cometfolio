import { FormEvent, useState } from "react";
import { api } from "../api/client";
import { kindLabel, signedAmount, FlowLine } from "../cashLedger";
import { fmtMoney, todayLocalISO } from "../format";
import { Field, ErrorNote } from "../components/ui";

type FormKind = "deposit" | "withdrawal" | "interest" | "reward" | "exchange";
const FORM_KINDS: FormKind[] = ["deposit", "withdrawal", "interest", "reward", "exchange"];

const CURRENCIES = ["EUR", "USD", "GBP", "CHF"];

function CurrencyInput({
  value, onChange, baseCurrency, listId, label,
}: { value: string; onChange: (v: string) => void; baseCurrency: string; listId: string; label: string }) {
  return (
    <Field label={label}>
      <input
        required
        maxLength={3}
        list={listId}
        value={value}
        onChange={(e) => onChange(e.target.value.toUpperCase())}
        style={{ width: 70 }}
      />
      <datalist id={listId}>
        {[baseCurrency, ...CURRENCIES]
          .filter((c, i, all) => all.indexOf(c) === i)
          .map((c) => (
            <option key={c} value={c} />
          ))}
      </datalist>
    </Field>
  );
}

/** The button for a panel's heading bar that opens the form under it (the
 * Dashboard's Cash positions and the Goal page's deposits). */
export function AddCashFlowButton({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  return (
    <button type="button" className={open ? "ghost" : undefined} aria-expanded={open} onClick={onToggle}>
      {open ? "Close" : "Add cash flow"}
    </button>
  );
}

/** The form with what counts as money put in. It stays open after a save, for
 * the next one, and says what was added. */
export function AddCashFlow({ onSaved, baseCurrency }: { onSaved: () => void; baseCurrency: string }) {
  return (
    <div className="cash-add">
      <CashFlowForm onSaved={onSaved} baseCurrency={baseCurrency} />
      <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
        Broker statements import their cash rows by themselves. Only deposits and withdrawals count as
        money put in; interest and rewards are income, and an exchange only moves money between
        currencies.
      </div>
    </div>
  );
}

/** The "Add cash flow" form: a deposit, a withdrawal, interest, a reward,
 * or an exchange (two amounts in two currencies, saved as one entry). */
export function CashFlowForm({ onSaved, baseCurrency }: { onSaved: () => void; baseCurrency: string }) {
  const today = todayLocalISO();
  const [added, setAdded] = useState<string | null>(null);
  const [date, setDate] = useState(today);
  const [kind, setKind] = useState<FormKind>("deposit");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState(baseCurrency);
  // An exchange: what left, what arrived.
  const [toAmount, setToAmount] = useState("");
  const [toCurrency, setToCurrency] = useState(baseCurrency === "USD" ? "EUR" : "USD");
  const [notes, setNotes] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (saving) return; // guard against a double-click recording the entry twice
    setError(null);
    setAdded(null);
    setSaving(true);
    try {
      const n = Math.abs(Number(amount));
      if (kind === "exchange") {
        await api.addExchange({
          date,
          from_currency: currency,
          from_amount: n,
          to_currency: toCurrency,
          to_amount: Math.abs(Number(toAmount)),
          notes,
        });
      } else {
        // The amount is always typed positive; the kind carries the sign.
        await api.addCashFlow({
          date,
          amount: signedAmount(kind, amount),
          currency,
          notes,
          kind,
        });
      }
      setAdded(
        kind === "exchange"
          ? `Added: exchange of ${fmtMoney(n, currency)} to ${fmtMoney(Math.abs(Number(toAmount)), toCurrency)} on ${date}.`
          : `Added: ${kindLabel(kind).toLowerCase()} of ${fmtMoney(kind === "interest" ? Number(amount) : n, currency)} on ${date}.`,
      );
      setAmount("");
      setToAmount("");
      setNotes("");
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const exchange = kind === "exchange";
  return (
    <form onSubmit={submit}>
      <div className="form-row">
        <Field label="Kind" style={{ width: "100%" }}>
          <div className="act-buttons cash-kinds">
            {FORM_KINDS.map((k) => (
              <button
                key={k}
                type="button"
                className={`ghost${kind === k ? " active" : ""}`}
                onClick={() => setKind(k)}
              >
                {kindLabel(k)}
              </button>
            ))}
          </div>
        </Field>
        <Field label="Date">
          <input type="date" required max={today} value={date} onChange={(e) => setDate(e.target.value)} />
        </Field>
        <Field label={exchange ? "Amount out" : "Amount"}>
          <input
            required
            type="number"
            step="any"
            min={kind === "interest" ? undefined : "0"}
            placeholder="e.g. 500"
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            style={{ width: 150 }}
          />
        </Field>
        <CurrencyInput
          label={exchange ? "From" : "Currency"}
          value={currency}
          onChange={setCurrency}
          baseCurrency={baseCurrency}
          listId="cashflow-currencies"
        />
        {exchange && (
          <>
            <Field label="Amount in">
              <input
                required
                type="number"
                step="any"
                min="0"
                placeholder="e.g. 540"
                value={toAmount}
                onChange={(e) => setToAmount(e.target.value)}
                style={{ width: 150 }}
              />
            </Field>
            <CurrencyInput
              label="To"
              value={toCurrency}
              onChange={setToCurrency}
              baseCurrency={baseCurrency}
              listId="cashflow-currencies-to"
            />
          </>
        )}
        <Field label="Notes" style={{ flex: 1, minWidth: 120 }}>
          <input placeholder="Optional" value={notes} onChange={(e) => setNotes(e.target.value)} />
        </Field>
        <button type="submit" disabled={saving}>{saving ? "Adding…" : "Add"}</button>
      </div>
      {kind === "interest" && (
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
          Interest keeps its sign: negative = interest charged.
        </div>
      )}
      {exchange && (
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
          One entry, two currencies: it moves cash between them and never counts as a deposit or a withdrawal.
        </div>
      )}
      {added && (
        <div role="status" style={{ fontSize: 12, marginTop: 6 }}>
          {added}
        </div>
      )}
      {error && <ErrorNote message={error} />}
    </form>
  );
}

/** The pencil's form: the row (or both sides of an exchange) in place. The
 * kind of a plain row can change between deposit, withdrawal, interest and
 * reward; an exchange keeps its currencies and edits both amounts. */
export function CashFlowEditForm({
  line, onCancel, onSaved,
}: { line: FlowLine; onCancel: () => void; onSaved: () => void }) {
  const today = todayLocalISO();
  const main = line.type === "exchange" ? line.out : line.flow;
  const partner = line.type === "exchange" ? line.into : null;
  const [date, setDate] = useState(main.date);
  const [kind, setKind] = useState(main.kind);
  const [amount, setAmount] = useState(String(main.kind === "interest" ? main.amount : Math.abs(main.amount)));
  const [currency, setCurrency] = useState(main.currency);
  const [partnerAmount, setPartnerAmount] = useState(partner ? String(Math.abs(partner.amount)) : "");
  const [notes, setNotes] = useState(main.notes);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (saving) return;
    setError(null);
    setSaving(true);
    try {
      const n = Math.abs(Number(amount));
      if (partner) {
        await api.updateCashFlow(main.id, {
          date,
          amount: -n,
          currency,
          notes,
          partner_amount: Math.abs(Number(partnerAmount)),
        });
      } else {
        await api.updateCashFlow(main.id, {
          date,
          amount: signedAmount(kind, amount),
          currency,
          notes,
          kind,
        });
      }
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={submit} className="cash-edit">
      <div className="form-row">
        {!partner && (
          <Field label="Kind">
            <select value={kind} onChange={(e) => setKind(e.target.value)}>
              {FORM_KINDS.filter((k) => k !== "exchange").map((k) => (
                <option key={k} value={k}>
                  {kindLabel(k)}
                </option>
              ))}
            </select>
          </Field>
        )}
        <Field label="Date">
          <input type="date" required max={today} value={date} onChange={(e) => setDate(e.target.value)} />
        </Field>
        <Field label={<>{partner ? `Out (${main.currency})` : "Amount"}</>}>
          <input
            required
            type="number"
            step="any"
            min={kind === "interest" ? undefined : "0"}
            value={amount}
            onChange={(e) => setAmount(e.target.value)}
            style={{ width: 130 }}
          />
        </Field>
        {partner ? (
          <Field label={<>{`In (${partner.currency})`}</>}>
            <input
              required
              type="number"
              step="any"
              min="0"
              value={partnerAmount}
              onChange={(e) => setPartnerAmount(e.target.value)}
              style={{ width: 130 }}
            />
          </Field>
        ) : (
          <Field label="Currency">
            <input
              required
              maxLength={3}
              value={currency}
              onChange={(e) => setCurrency(e.target.value.toUpperCase())}
              style={{ width: 70 }}
            />
          </Field>
        )}
        <Field label="Notes" style={{ flex: 1, minWidth: 120 }}>
          <input value={notes} onChange={(e) => setNotes(e.target.value)} />
        </Field>
        <button type="submit" disabled={saving}>{saving ? "Saving…" : "Save"}</button>
        <button type="button" className="ghost" onClick={onCancel}>Cancel</button>
      </div>
      {kind === "interest" && (
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
          Interest keeps its sign: negative = interest charged.
        </div>
      )}
      {error && <ErrorNote message={error} />}
    </form>
  );
}
