import { describe, expect, it } from "vitest";

import type { IncomeReport, SplitOffer } from "./api/client";
import { CATEGORICAL } from "./chartTheme";
import {
  MAX_NAMED,
  OTHER,
  OTHER_COLOR,
  canApply,
  foldRows,
  incomeChartData,
  incomeNote,
  periodLabel,
  isPlainSplitRatio,
  splitOfferDetail,
  splitOfferLine,
  suggestionMath,
  waitingLine,
  yearOnYear,
} from "./income";

const offer = (over: Partial<SplitOffer> = {}): SplitOffer => ({
  ticker: "AAA",
  date: "2026-09-15",
  ratio: 2,
  label: "2-for-1",
  state: "offer",
  reason: "",
  trades: 3,
  held: true,
  ...over,
});

function report(over: Partial<IncomeReport> = {}): IncomeReport {
  return {
    base_currency: "EUR",
    months: [
      { key: "2026-10", total: 30, by_ticker: { AAA: 10, BBB: 20 } },
      { key: "2026-11", total: 5, by_ticker: { AAA: 5 } },
    ],
    years: [
      { key: "2025", total: 40, by_ticker: { BBB: 40 } },
      { key: "2026", total: 35, by_ticker: { AAA: 15, BBB: 20 } },
    ],
    tickers: ["BBB", "AAA"],
    recorded_count: 5,
    last_12m: 35,
    prior_12m: 28,
    forward_12m: 40,
    forward_incomplete: false,
    holdings: [],
    unconverted: [],
    ...over,
  };
}

describe("split offers", () => {
  it("says the split the way the holding row shows it", () => {
    expect(splitOfferLine(offer())).toBe("2-for-1 on 2026-09-15");
  });

  it("offers Apply for an offer and a question, never for mixed trades", () => {
    expect(canApply(offer())).toBe(true);
    expect(canApply(offer({ state: "check", reason: "no_prices" }))).toBe(true);
    expect(canApply(offer({ state: "mixed", reason: "mixed" }))).toBe(false);
  });

  it("explains each state in plain words", () => {
    expect(splitOfferDetail(offer())).toContain("your 3 trades before it are still on the old share count");
    expect(splitOfferDetail(offer({ trades: 1 }))).toContain("your 1 trade before it is still on the old share count. Apply rescales it");
    expect(splitOfferDetail(offer({ state: "mixed" }))).toContain("Fix those trades by hand, then dismiss this");
    for (const reason of ["no_prices", "no_priced_trades", "small_ratio", "unclear"]) {
      const text = splitOfferDetail(offer({ state: "check", reason }));
      expect(text).toContain("Apply only if your broker still shows the old share count");
      expect(text).not.toContain("undefined");
    }
    expect(splitOfferDetail(offer({ state: "check", reason: "small_ratio" }))).toContain("spin-off");
  });

  it("warns when the ratio is not one a company announces", () => {
    for (const r of [2, 3, 1.5, 10, 0.5, 0.25, 0.1, 2 / 3, 5 / 4]) expect(isPlainSplitRatio(r)).toBe(true);
    for (const r of [1.37, 1.0372, 0.73, 0, -2, NaN]) expect(isPlainSplitRatio(r)).toBe(false);
    expect(splitOfferDetail(offer({ ratio: 1.37, label: "1.37-for-1" }))).toContain(
      "Apply only if your broker shows the share count multiplied by it"
    );
    expect(splitOfferDetail(offer())).not.toContain("unusual");
  });
});

describe("dividends to confirm", () => {
  it("shows how a suggestion was worked out", () => {
    expect(
      suggestionMath({ ticker: "AAA", ex_date: "2026-08-20", shares: 10, per_share: 0.55, amount: 5.5, currency: "USD" })
    ).toBe("10 × 0.55");
  });

  it("says why a ticker waits", () => {
    expect(waitingLine({ ticker: "AAA", reason: "split", detail: "2-for-1 on 2026-09-15" })).toBe(
      "AAA: waiting for a split (2-for-1 on 2026-09-15). Apply it or dismiss it on the holding row first; until then the share counts could be off."
    );
    expect(waitingLine({ ticker: "AAA.L", reason: "unit", detail: "" })).toContain("pence or pounds");
    expect(waitingLine({ ticker: "AAA.L", reason: "currency", detail: "" })).toContain("another currency");
  });

  it("folds a long list, but never to hide a single row", () => {
    const rows = Array.from({ length: 9 }, (_, i) => i);
    expect(foldRows(rows, false)).toEqual({ shown: [0, 1, 2, 3, 4], hidden: 4 });
    expect(foldRows(rows, true)).toEqual({ shown: rows, hidden: 0 });
    expect(foldRows(rows.slice(0, 6), false)).toEqual({ shown: rows.slice(0, 6), hidden: 0 });
  });
});

describe("the income chart", () => {
  it("stacks by ticker with the colour following the ticker, not the view", () => {
    const months = incomeChartData(report(), "months");
    const years = incomeChartData(report(), "years");
    expect(months.categories).toEqual([periodLabel("2026-10"), periodLabel("2026-11")]);
    expect(months.series).toEqual([
      { name: "BBB", color: CATEGORICAL[0], data: [20, 0] },
      { name: "AAA", color: CATEGORICAL[1], data: [10, 5] },
    ]);
    expect(months.totals).toEqual([30, 5]);
    // In the years view AAA paid nothing in 2025 and is second again: same colours.
    expect(years.series.map((s) => [s.name, s.color])).toEqual([
      ["BBB", CATEGORICAL[0]],
      ["AAA", CATEGORICAL[1]],
    ]);
    expect(years.categories).toEqual(["2025", "2026"]);
  });

  it("folds tickers past the seventh into a grey Other", () => {
    const tickers = Array.from({ length: 10 }, (_, i) => `T${i}`);
    const byTicker = Object.fromEntries(tickers.map((t, i) => [t, 10 - i]));
    const r = report({
      tickers,
      months: [{ key: "2026-11", total: 55, by_ticker: byTicker }],
    });
    const data = incomeChartData(r, "months");
    expect(data.series).toHaveLength(MAX_NAMED + 1);
    const other = data.series[data.series.length - 1];
    expect(other).toEqual({ name: OTHER, color: OTHER_COLOR, data: [3 + 2 + 1] });
    expect(new Set(data.series.map((s) => s.color)).size).toBe(MAX_NAMED + 1);
  });

  it("leaves out a ticker that paid nothing in the view", () => {
    const r = report({ tickers: ["BBB", "AAA", "CCC"] });
    expect(incomeChartData(r, "months").series.map((s) => s.name)).toEqual(["BBB", "AAA"]);
  });

  it("labels months short and keeps years as they are", () => {
    expect(periodLabel("2026")).toBe("2026");
    expect(periodLabel("2026-01")).toMatch(/Jan/);
  });

  it("compares the last 12 months with the 12 before", () => {
    expect(yearOnYear({ last_12m: 35, prior_12m: 28 })).toBeCloseTo(25);
    expect(yearOnYear({ last_12m: 35, prior_12m: 0 })).toBeNull();
  });

  it("says why a holding has no estimate", () => {
    expect(incomeNote("split")).toContain("split");
    expect(incomeNote("no_history")).toContain("no dividends");
  });
});
