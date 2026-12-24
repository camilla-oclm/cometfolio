import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { ContributionReport, DepositSplit } from "../api/client";
import { ContributionBody, contributionDeps, periodKey } from "./ContributionPanel";
import { DepositResult, parseAmount } from "./DepositCalculator";

const report = (over: Partial<ContributionReport> = {}): ContributionReport => ({
  base_currency: "USD", anchor: "2026-10-17", as_of: "2026-11-16", twr_pct: 4.5, sum_pp: 4.5,
  contributions: [
    { ticker: "AAA", contribution_pp: 5 },
    { ticker: "BBB", contribution_pp: -0.5 },
  ],
  unpriced: [],
  ...over,
});

describe("ContributionPanel", () => {
  it("asks again when the benchmark changes, like the chart", () => {
    const spy = contributionDeps(30, 1, "SPY");
    expect(contributionDeps(30, 1, "SPY")).toEqual(spy);
    expect(contributionDeps(30, 1, "QQQ")).not.toEqual(spy);
    expect(contributionDeps(91, 1, "SPY")).not.toEqual(spy);
    expect(contributionDeps(30, 2, "SPY")).not.toEqual(spy);
  });
});

describe("ContributionBody", () => {
  it("lists gains and losses and a total that is the chart's return", () => {
    const html = renderToStaticMarkup(<ContributionBody report={report()} />);
    expect(html).toContain("AAA");
    expect(html).toContain("+5.00");
    expect(html).toContain("-0.50");
    expect(html).toContain("+4.50%");
    expect(html).toContain("Total");
  });
  it("says so when nothing moved or there is no history", () => {
    expect(renderToStaticMarkup(<ContributionBody report={report({ contributions: [], twr_pct: 0 })} />))
      .toContain("Nothing moved");
    expect(renderToStaticMarkup(<ContributionBody report={report({ twr_pct: null, contributions: [] })} />))
      .toContain("No priced history");
  });
  it("names the tickers left out for lack of prices", () => {
    expect(renderToStaticMarkup(<ContributionBody report={report({ unpriced: ["ZZZ"] })} />))
      .toContain("ZZZ");
  });
  it("maps the Dashboard's pills to the server's periods", () => {
    expect([30, 91, 182, 365, null].map(periodKey)).toEqual(["1mo", "3mo", "6mo", "1y", "all"]);
  });
});

const split = (over: Partial<DepositSplit> = {}): DepositSplit => ({
  base_currency: "USD", amount: 1000, total_before: 1000, total_after: 2000, has_caps: true,
  themes: [
    { id: 1, name: "Alpha", color: 0, cap_pct: 30, before_pct: 10, after_pct: 30, amount: 500,
      names: [{ ticker: "AAA", weight_pct: 10 }], unpriced: [] },
    { id: 2, name: "Empty", color: 1, cap_pct: 10, before_pct: 0, after_pct: 10, amount: 200,
      names: [], unpriced: [] },
  ],
  leftover: 300,
  ...over,
});

describe("DepositResult", () => {
  it("shows the amount, before and after, held names and the not-advice label", () => {
    const html = renderToStaticMarkup(<DepositResult split={split()} />);
    expect(html).toContain("Alpha");
    expect(html).toContain("10.0% → 30.0%");
    expect(html).toContain("AAA 10.0%");
    expect(html).toContain("No held names yet");
    expect(html).toContain("not advice");
  });
  it("says plainly that no theme has room for the leftover", () => {
    expect(renderToStaticMarkup(<DepositResult split={split()} />)).toContain("No theme has room for it");
    expect(renderToStaticMarkup(<DepositResult split={split({ leftover: 0 })} />)).not.toContain("left over");
  });
  it("explains it needs caps when there are none", () => {
    const html = renderToStaticMarkup(<DepositResult split={split({ has_caps: false, themes: [] })} />);
    expect(html).toContain("needs at least one theme with a cap");
  });
});

describe("parseAmount", () => {
  it("takes positive numbers and refuses the rest", () => {
    expect(parseAmount("1,500")).toBe(1500);
    expect(parseAmount(" 20.5 ")).toBe(20.5);
    for (const bad of ["", "0", "-3", "abc", "NaN", "2000400000"]) expect(parseAmount(bad)).toBeUndefined();
  });
});
