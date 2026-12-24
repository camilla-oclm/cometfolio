import { describe, expect, it } from "vitest";
import { inView, inflationSentence, kindName, signOf, signedAmount, wealthParts } from "./goalAssets";

describe("outside assets (E4)", () => {
  it("a debt counts negative, everything else positive", () => {
    expect(signOf("debt")).toBe(-1);
    for (const k of ["savings", "pension", "property", "other"]) expect(signOf(k)).toBe(1);
  });

  it("writes a debt with a minus so the line reads the way it counts", () => {
    const fmt = (v: number) => `$${v.toFixed(2)}`;
    expect(signedAmount({ kind: "debt" }, 3000, fmt)).toBe("−$3000.00");
    expect(signedAmount({ kind: "savings" }, 3000, fmt)).toBe("$3000.00");
  });

  it("names the kinds in plain words", () => {
    expect(kindName("savings")).toBe("Savings");
    expect(kindName("debt")).toBe("Debt");
    expect(kindName("weird")).toBe("weird");
  });

  it("splits total wealth into holdings, cash and outside", () => {
    const parts = wealthParts({
      current_value: 1000,
      cash_total: null,
      outside: { total: -250, count: 1, assets: [], unconverted: [] },
    });
    expect(parts).toEqual({ holdings: 1000, cash: null, outside: -250, hasOutside: true });
  });
});

describe("inflation (E5)", () => {
  it("real = nominal x the month's deflator, nominal as it is", () => {
    expect(inView(1200, 1 / 1.12, true)).toBeCloseTo(1071.43, 2);
    expect(inView(1200, 1 / 1.12, false)).toBe(1200);
    expect(inView(null, 0.9, true)).toBeNull();
    // No deflator (inflation off): the figure is untouched in either view.
    expect(inView(1200, undefined, true)).toBe(1200);
  });

  const fmt = (v: number) => `$${v}`;
  it("says what will be needed at the ETA", () => {
    const s = inflationSentence(
      { rate_pct: 12, target_today: 1000, eta_months: 12, years_to_eta: 1, target_at_eta: 1120, horizon_months: 480 },
      fmt,
    );
    expect(s).toContain("12% a year");
    expect(s).toContain("today's money");
    expect(s).toContain("in 1 years, you will need $1120");
  });

  it("says plainly when the rising target is never reached", () => {
    const s = inflationSentence(
      { rate_pct: 50, target_today: 1000, eta_months: null, years_to_eta: null, target_at_eta: null, horizon_months: 480 },
      fmt,
    );
    expect(s).toContain("does not catch it within 40 years");
  });
});
