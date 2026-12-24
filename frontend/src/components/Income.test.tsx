import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import type { DividendSuggestions, IncomeReport, SplitOffer } from "../api/client";
import { SURFACE } from "../chartTheme";
import { fmtDay } from "../format";
import DividendsToConfirm from "./DividendsPanel";
import IncomePanel, { incomeChartOption } from "./IncomePanel";
import SplitOfferBox from "./SplitOffer";

// What a folding panel holds is checked here open; the folding has its own test.
vi.mock("./PhoneFold", () => ({
  default: (p: { title: unknown; children: unknown }) => (
    <section>
      <h3>{p.title as string}</h3>
      {p.children as string}
    </section>
  ),
}));

const noop = () => {};

function suggestions(over: Partial<DividendSuggestions> = {}): DividendSuggestions {
  return {
    suggestions: [
      { ticker: "AAA", ex_date: "2026-08-20", shares: 10, per_share: 0.55, amount: 5.5, currency: "USD" },
      { ticker: "BBB", ex_date: "2026-06-05", shares: 4, per_share: 1.48, amount: 5.92, currency: "USD" },
      { ticker: "CCC.L", ex_date: "2026-05-21", shares: 100, per_share: 0.2918, amount: 29.18, currency: "GBP" },
    ],
    dismissed: [],
    waiting: [],
    checked_at: "2026-11-17T06:00:00+00:00",
    ...over,
  };
}

function emptyReport(over: Partial<IncomeReport> = {}): IncomeReport {
  return {
    base_currency: "USD",
    months: Array.from({ length: 24 }, (_, i) => ({ key: `2026-${String((i % 12) + 1).padStart(2, "0")}`, total: 0, by_ticker: {} })),
    years: [],
    tickers: [],
    recorded_count: 0,
    last_12m: 0,
    prior_12m: 0,
    forward_12m: null,
    forward_incomplete: false,
    holdings: [],
    unconverted: [],
    ...over,
  };
}

describe("Dividends to confirm", () => {
  it("is not on the page when there is nothing to confirm", () => {
    expect(renderToStaticMarkup(<DividendsToConfirm data={null} onChanged={noop} />)).toBe("");
    const none = suggestions({ suggestions: [] });
    expect(renderToStaticMarkup(<DividendsToConfirm data={none} onChanged={noop} />)).toBe("");
  });

  it("lists each suggestion with its working, the amount, Confirm and Dismiss", () => {
    const html = renderToStaticMarkup(<DividendsToConfirm data={suggestions()} onChanged={noop} />);
    expect(html).toContain("Dividends to confirm (3)");
    expect(html).toContain(`ex-date ${fmtDay("2026-08-20")}`);
    expect(html).toContain("10 × 0.55 USD per share");
    expect(html).toContain("$5.50");
    expect(html).toContain("£29.18");
    expect(html.match(/>Confirm</g)).toHaveLength(3);
    expect(html.match(/>Dismiss</g)).toHaveLength(3);
    expect(html).toContain("Dismiss all");
    expect(html).toContain("how it works");
  });

  it("says which tickers wait, even with nothing to confirm", () => {
    const data = suggestions({
      suggestions: [],
      waiting: [{ ticker: "AAA", reason: "split", detail: "2-for-1 on 2026-09-15" }],
    });
    const html = renderToStaticMarkup(<DividendsToConfirm data={data} onChanged={noop} />);
    expect(html).toContain("Dividends to confirm</h3>");
    expect(html).toContain("waiting for a split (2-for-1 on 2026-09-15)");
    expect(html).not.toContain("Dismiss all");
  });

  it("folds a long list", () => {
    const many = Array.from({ length: 12 }, (_, i) => ({
      ticker: `T${i}`, ex_date: "2026-08-20", shares: 1, per_share: 1, amount: 1, currency: "USD",
    }));
    const html = renderToStaticMarkup(
      <DividendsToConfirm data={suggestions({ suggestions: many })} onChanged={noop} />
    );
    expect(html.match(/>Confirm</g)).toHaveLength(3);
    expect(html).toContain("Show 9 more");
  });
});

describe("the split offer on a holding row", () => {
  const offer: SplitOffer = {
    ticker: "AAA", date: "2026-09-15", ratio: 2, label: "2-for-1",
    state: "offer", reason: "", trades: 2, held: true,
  };

  it("names the split and offers Apply and Dismiss", () => {
    const html = renderToStaticMarkup(<SplitOfferBox offer={offer} onApplied={noop} onDismissed={noop} />);
    expect(html).toContain("<strong>AAA</strong> 2-for-1 on 2026-09-15");
    expect(html).toContain(">Apply<");
    expect(html).toContain(">Dismiss<");
  });

  it("has no Apply when some trades look adjusted and some do not", () => {
    const mixed = { ...offer, state: "mixed", reason: "mixed" };
    const html = renderToStaticMarkup(<SplitOfferBox offer={mixed} onApplied={noop} onDismissed={noop} />);
    expect(html).not.toContain(">Apply<");
    expect(html).toContain(">Dismiss<");
    expect(html).toContain("check");
  });
});

describe("the Income panel", () => {
  it("has a plain empty state for a book with no dividends", () => {
    const html = renderToStaticMarkup(
      <IncomePanel report={emptyReport()} loading={false} error={null} suggestions={null} onChanged={noop} />
    );
    expect(html).toContain("<h3>Income</h3>");
    expect(html).toContain("No dividends recorded yet");
    expect(html).not.toContain("canvas");
  });

  it("shows dismissed suggestions here when the confirm panel is not on the page", () => {
    const data = suggestions({
      suggestions: [],
      dismissed: [{ ticker: "AAA", ex_date: "2026-02-12", shares: 10, per_share: 0.64, amount: 6.4, currency: "USD" }],
    });
    const html = renderToStaticMarkup(
      <IncomePanel report={emptyReport()} loading={false} error={null} suggestions={data} onChanged={noop} />
    );
    expect(html).toContain("Dismissed (1)");
    expect(html).toContain(">Restore<");
  });

  it("builds stacked bars with a surface gap between segments", () => {
    const report = emptyReport({
      months: [{ key: "2026-11", total: 15, by_ticker: { AAA: 10, BBB: 5 } }],
      tickers: ["AAA", "BBB"],
      recorded_count: 2,
    });
    const option = incomeChartOption(report, "months");
    expect(option.series.map((s) => [s.name, s.type, s.stack])).toEqual([
      ["AAA", "bar", "income"],
      ["BBB", "bar", "income"],
    ]);
    expect(option.series[0].itemStyle).toMatchObject({ borderColor: SURFACE, borderWidth: 1 });
    const tip = option.tooltip.formatter([
      { dataIndex: 0, marker: "•", seriesName: "AAA", value: 10, axisValue: "Nov 26" },
      { dataIndex: 0, marker: "•", seriesName: "BBB", value: 5, axisValue: "Nov 26" },
    ]);
    expect(tip).toBe("<strong>Nov 26</strong> · $15.00<br/>• AAA: $10.00<br/>• BBB: $5.00");
  });
});
