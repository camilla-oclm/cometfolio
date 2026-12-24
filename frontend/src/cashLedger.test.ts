import { describe, expect, it } from "vitest";

import { baseChangeMessage, exchangeLabel, groupFlows, kindLabel, signedAmount, tagFor } from "./cashLedger";
import type { CashFlow } from "./api/client";

const flow = (over: Partial<CashFlow>): CashFlow => ({
  id: 1, date: "2026-03-01", amount: 100, currency: "USD", notes: "", kind: "deposit", pair_id: null, ...over,
});

describe("groupFlows", () => {
  it("shows an exchange as one line, out side first, and leaves the rest alone", () => {
    const rows = [
      flow({ id: 5, kind: "interest", amount: 0.4 }),
      flow({ id: 4, kind: "exchange", pair_id: 9, amount: 540, currency: "USD" }),
      flow({ id: 3, kind: "exchange", pair_id: 9, amount: -500, currency: "EUR" }),
      flow({ id: 2, kind: "deposit" }),
    ];
    const lines = groupFlows(rows);
    expect(lines.map((l) => l.type)).toEqual(["single", "exchange", "single"]);
    const ex = lines[1];
    if (ex.type !== "exchange") throw new Error("expected an exchange");
    expect(ex.out.id).toBe(3);
    expect(ex.into.id).toBe(4);
  });
  it("shows a lone exchange row (partner missing) as a single line", () => {
    const lines = groupFlows([flow({ kind: "exchange", pair_id: 3, amount: -5, currency: "EUR" })]);
    expect(lines).toHaveLength(1);
    expect(lines[0].type).toBe("single");
  });
});

describe("exchangeLabel", () => {
  it("reads like the plan: money out, money in, the rate", () => {
    expect(exchangeLabel(-500, "EUR", 540, "USD")).toBe("€500.00 → $540.00, rate 1.08");
  });
  it("keeps four decimals for a small rate", () => {
    expect(exchangeLabel(-1000, "USD", 0.5, "BTC")).toContain("rate 0.0005");
  });
});

describe("kindLabel and tagFor", () => {
  it("names every kind", () => {
    expect(kindLabel("reward")).toBe("Promotion reward");
    expect(kindLabel("interest")).toBe("Interest");
  });
  it("tags only what is not plainly a deposit or withdrawal", () => {
    expect(tagFor("deposit")).toBeNull();
    expect(tagFor("withdrawal")).toBeNull();
    expect(tagFor("interest")).toBe("Interest");
    expect(tagFor("reward")).toBe("Reward");
  });
});

describe("signedAmount", () => {
  it("interest keeps the sign as typed (negative = interest charged)", () => {
    expect(signedAmount("interest", "-0.2")).toBe(-0.2);
    expect(signedAmount("interest", "0.4")).toBe(0.4);
  });
  it("a withdrawal is always negative, the others positive", () => {
    expect(signedAmount("withdrawal", "50")).toBe(-50);
    expect(signedAmount("withdrawal", "-50")).toBe(-50);
    expect(signedAmount("deposit", "50")).toBe(50);
    expect(signedAmount("reward", "3")).toBe(3);
  });
});

describe("baseChangeMessage", () => {
  it("names what is not converted", () => {
    const text = baseChangeMessage("USD", "EUR", [
      { key: "goal_target", label: "The goal's target amount", value: 250000 },
      { key: "monthly_plan", label: "The monthly plan", value: 800 },
    ]);
    expect(text).toContain("USD to EUR");
    expect(text).toContain("not converted");
    expect(text).toContain("the goal's target amount (250,000)");
    expect(text).toContain("the monthly plan (800)");
  });
  it("says so when nothing is stored in a currency of its own", () => {
    expect(baseChangeMessage("USD", "EUR", [])).toContain("Nothing you typed");
  });
});
