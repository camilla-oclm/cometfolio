import { FormEvent, useState } from "react";

import { parseDecimal } from "../amount";
import { api, DepositSplit, DepositTheme } from "../api/client";
import { fmtMoney, fmtPct1 } from "../format";
import { ThemeDot } from "./Themes";
import { ErrorNote, Field, Fold, Hint } from "./ui";

/** The server refuses more than this (an absurd amount, most likely a typo). */
export const MAX_AMOUNT = 1_000_000_000;

/** "1,500" / "1500,50" -> number; undefined when it isn't a positive number
 * the calculator will take. */
export function parseAmount(raw: string): number | undefined {
  const n = parseDecimal(raw);
  return n !== undefined && n > 0 && n <= MAX_AMOUNT ? n : undefined;
}

function ThemeLine({ t, base }: { t: DepositTheme; base: string }) {
  return (
    <div className="deposit-theme">
      <div className="row-split" style={{ gap: 8, alignItems: "baseline" }}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
          <ThemeDot color={t.color} />
          <span className="theme-name" style={{ fontWeight: 600 }}>{t.name}</span>
        </span>
        <span className="deposit-amount" style={{ color: t.amount > 0 ? "var(--green)" : "var(--muted)" }}>
          {t.amount > 0 ? `+${fmtMoney(t.amount, base)}` : fmtMoney(0, base)}
        </span>
      </div>
      <div className="muted small">
        {fmtPct1(t.before_pct)} → {fmtPct1(t.after_pct)}
        {t.cap_pct != null ? ` of a ${fmtPct1(t.cap_pct)} cap` : " · no cap, so nothing added"}
      </div>
      <div className="muted small">
        {t.names.length > 0
          ? `Held: ${t.names.map((n) => `${n.ticker} ${fmtPct1(n.weight_pct)}`).join(", ")}`
          : "No held names yet: this theme has room, but nothing in it is owned."}
      </div>
      {t.unpriced.length > 0 && (
        <div className="small" style={{ color: "var(--amber)" }}>
          ⚠ No live price for {t.unpriced.join(", ")}: not counted in the weights.
        </div>
      )}
    </div>
  );
}

/** The result as drawn (pure given the data, for the tests). */
export function DepositResult({ split }: { split: DepositSplit }) {
  const base = split.base_currency;
  if (!split.has_caps) {
    return (
      <div className="muted" style={{ fontSize: 13, marginTop: 8 }}>
        This needs at least one theme with a cap. Give a theme a cap in Settings → Themes and
        the calculator fills the themes furthest below their caps first.
      </div>
    );
  }
  return (
    <div style={{ marginTop: 8 }}>
      <div className="muted small">
        Depositing {fmtMoney(split.amount, base)} on {fmtMoney(split.total_before, base)} of priced
        holdings (cash left out), the weights below are measured on {fmtMoney(split.total_after, base)}.
      </div>
      {split.themes.map((t) => (
        <ThemeLine key={t.id ?? t.name} t={t} base={base} />
      ))}
      {split.leftover > 0 && (
        <div className="deposit-left">
          <strong>{fmtMoney(split.leftover, base)} left over.</strong> No theme has room for it: every
          theme with a cap is already at its cap.
        </div>
      )}
      <div className="muted small" style={{ marginTop: 8 }}>From your caps, not advice.</div>
    </div>
  );
}

/** Stage 10 (E6): "if I deposit X, where does it go?" on the Risk page's
 * Themes card. Pure arithmetic from the caps; the server does it. */
export default function DepositCalculator() {
  const [raw, setRaw] = useState("");
  const [split, setSplit] = useState<DepositSplit | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(e: FormEvent) {
    e.preventDefault();
    const amount = parseAmount(raw);
    if (amount === undefined) {
      setSplit(null);
      return setError("Enter an amount above zero and under a billion, like 1500.");
    }
    setBusy(true);
    try {
      setSplit(await api.depositSplit(amount));
      setError(null);
    } catch (err) {
      setSplit(null);
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Fold summary="Split a deposit across the caps" className="deposit-calc">
      <Hint label="how it works" className="mb">
        Type an amount you plan to add (in your base currency). The themes with a cap are the
        targets: the money goes to the one furthest below its cap first, then to the next as
        their gaps even out, until it runs out or every capped theme is at its cap. Holdings in
        no theme and themes without a cap get nothing, but they stay in the total the weights are
        measured against. Weights before are the ones shown above. It is arithmetic from your
        caps, not advice.
      </Hint>
      <form onSubmit={run} className="deposit-form">
        <Field label="Deposit amount">
          <input
            inputMode="decimal"
            placeholder="1500"
            value={raw}
            onChange={(e) => setRaw(e.target.value)}
          />
        </Field>
        <button type="submit" disabled={busy}>
          {busy ? "Working…" : "Split it"}
        </button>
      </form>
      {error && <ErrorNote message={error} />}
      {split && <DepositResult split={split} />}
    </Fold>
  );
}
