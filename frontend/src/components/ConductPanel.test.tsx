import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { ConductReport } from "../api/client";
import { CheckRow, conductHeadline } from "./ConductPanel";
import { conductFlags } from "./CallActions";

function report(over: Partial<ConductReport> = {}): ConductReport {
  return {
    window_days: 90,
    since: "2026-06-10",
    trades: 12,
    currency: "EUR",
    min_trade_amount: 200,
    checks: [
      { key: "round_trip", label: "Round trips", level: "warn", detail: "ADS.DE sold 12 Aug, bought back 2 Sep (21 days)", tickers: ["ADS.DE"] },
      { key: "small_adds", label: "Small adds", level: "ok", detail: "every buy at or above the 200 EUR minimum", tickers: [] },
    ],
    next_trade_flags: { "ADS.DE": ["a buy now would be add #3 to ADS.DE this quarter"] },
    ...over,
  };
}

describe("conduct (WP6)", () => {
  it("headlines the flagged habits and renders a check with its level", () => {
    expect(conductHeadline(report())).toBe("1 habit flagged: Round trips");
    expect(conductHeadline(report({ checks: [] }))).toBe("clean over the last 90 days");
    const html = renderToStaticMarkup(<CheckRow check={report().checks[0]} />);
    expect(html).toContain("conduct-check warn");
    expect(html).toContain("ADS.DE sold 12 Aug");
  });

  it("flags the next buy on a name, and a buy under the soft minimum in the base currency", () => {
    expect(conductFlags(report(), "ADS.DE", "BUY", 500, "EUR")).toEqual([
      "a buy now would be add #3 to ADS.DE this quarter",
    ]);
    const small = conductFlags(report(), "AMGN", "BUY", 150, "EUR");
    expect(small).toHaveLength(1);
    expect(small[0]).toMatch(/^150(\.00)? EUR is under your 200 EUR soft minimum$/);
    expect(conductFlags(report(), "AMGN", "BUY", 150, "USD")).toEqual([]); // another currency: no size check
    expect(conductFlags(report(), "ADS.DE", "SELL", 150, "EUR")).toEqual([]); // the habits are buy-side
    expect(conductFlags(null, "ADS.DE", "BUY", 150, "EUR")).toEqual([]);
  });
});
