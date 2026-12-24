import type { CashFlow, PairCandidate } from "./api/client";
import { fmtMoney } from "./format";

/** Names for the cash-flow kinds the form and the list use. */
const KIND_LABELS: Record<string, string> = {
  deposit: "Deposit",
  withdrawal: "Withdrawal",
  interest: "Interest",
  reward: "Promotion reward",
  exchange: "Exchange",
};

export function kindLabel(kind: string): string {
  return KIND_LABELS[kind] ?? kind;
}

/** A small tag for what is not plainly money in or out; null for a deposit or
 * a withdrawal (the sign says it). */
export function tagFor(kind: string): string | null {
  if (kind === "deposit" || kind === "withdrawal") return null;
  return kind === "reward" ? "Reward" : kindLabel(kind);
}

export type FlowLine =
  | { type: "single"; flow: CashFlow }
  | { type: "exchange"; out: CashFlow; into: CashFlow };

/** The list's lines: the two rows of an exchange become one line (at the
 * position of whichever comes first), everything else stays a row. A pair
 * with a missing side stays a single row. */
export function groupFlows(rows: CashFlow[]): FlowLine[] {
  const byPair = new Map<number, CashFlow[]>();
  for (const r of rows) {
    if (r.kind === "exchange" && r.pair_id != null) {
      byPair.set(r.pair_id, [...(byPair.get(r.pair_id) ?? []), r]);
    }
  }
  const seen = new Set<number>();
  const lines: FlowLine[] = [];
  for (const r of rows) {
    const mates = r.kind === "exchange" && r.pair_id != null ? byPair.get(r.pair_id)! : null;
    if (mates && mates.length === 2) {
      if (seen.has(r.pair_id!)) continue;
      seen.add(r.pair_id!);
      const out = mates.find((m) => m.amount < 0) ?? mates[0];
      const into = mates.find((m) => m !== out)!;
      lines.push({ type: "exchange", out, into });
    } else {
      lines.push({ type: "single", flow: r });
    }
  }
  return lines;
}

/** "€500.00 → $540.00, rate 1.08": what left, what arrived, and how many of
 * the second per one of the first. */
export function exchangeLabel(outAmount: number, outCcy: string, inAmount: number, inCcy: string): string {
  const out = Math.abs(outAmount);
  const rate = out > 0 ? inAmount / out : 0;
  const digits = rate >= 0.1 ? 2 : 4;
  return `${fmtMoney(out, outCcy)} → ${fmtMoney(inAmount, inCcy)}, rate ${Number(rate.toFixed(digits))}`;
}

/** The offer's two rows, "€500.00 out and $540.00 in": what the question
 * and the Dismiss button name. */
export function pairOfferRows(c: PairCandidate): string {
  return `${fmtMoney(Math.abs(c.withdrawal_amount), c.withdrawal_currency)} out and ${fmtMoney(
    c.deposit_amount,
    c.deposit_currency,
  )} in`;
}

/** How close the two amounts are at that day's stored rate, when the server
 * knows one: what tells one exchange from two unrelated rows. */
export function pairOfferGap(c: PairCandidate): string | null {
  if (c.differs_pct == null) return null;
  if (c.differs_pct < 0.05) return "the same at that day's rate";
  return `${c.differs_pct.toFixed(1)}% apart at that day's rate`;
}

/** The signed amount a form sends. A withdrawal is always negative; deposits
 * and rewards positive; interest keeps the sign as typed (negative = interest
 * charged). */
export function signedAmount(kind: string, typed: string): number {
  const n = Number(typed);
  if (kind === "interest") return n;
  return kind === "withdrawal" ? -Math.abs(n) : Math.abs(n);
}

/** The question asked before the base currency changes. */
export function baseChangeMessage(
  from: string,
  to: string,
  items: { key: string; label: string; value: number }[],
): string {
  const head = `Change the base currency from ${from} to ${to}? Prices, holdings and cash flows are converted.`;
  if (items.length === 0) {
    return `${head} Nothing you typed is stored in a currency of its own, so nothing else is affected.`;
  }
  const list = items
    .map((i) => `${i.label.charAt(0).toLowerCase()}${i.label.slice(1)} (${i.value.toLocaleString("en-US", { maximumFractionDigits: 2 })})`)
    .join(", ");
  return (
    `${head} These are plain numbers and are not converted, so they will be read as ${to}: ${list}. ` +
    `Retype them if they should change.`
  );
}
