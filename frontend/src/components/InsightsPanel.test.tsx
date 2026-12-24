import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { Insights } from "../api/client";
import InsightsPanel, { DESCRIPTION_COLLAPSE_CHARS, Description, analystPrice } from "./InsightsPanel";

const long = "Advanced Micro Devices operates as a semiconductor company. ".repeat(12);

describe("Research description", () => {
  it("collapses a long summary behind a Read more toggle, without a fake ellipsis", () => {
    expect(long.length).toBeGreaterThan(DESCRIPTION_COLLAPSE_CHARS);
    const html = renderToStaticMarkup(<Description text={long} />);
    expect(html).toContain("clamped");
    expect(html).toContain("Read more");
    expect(html).not.toContain("…");
    expect(html).toContain(long.trim());
  });

  it("shows a short summary whole, with no toggle", () => {
    const html = renderToStaticMarkup(<Description text="A small company." />);
    expect(html).toContain("A small company.");
    expect(html).not.toContain("clamped");
    expect(html).not.toContain("Read more");
  });
});

describe("analystPrice (review C9)", () => {
  it("uses the header's quote, so the page shows one current price", () => {
    expect(analystPrice(262.5, 260)).toEqual({ value: 262.5, label: "Price (as in the header)" });
  });
  it("says it is the last close when there is no header quote", () => {
    expect(analystPrice(null, 260)).toEqual({ value: 260, label: "Price at the last close" });
    expect(analystPrice(undefined, undefined).value).toBeNull();
  });
});

describe("Free cash flow", () => {
  const data = (fundamentals: Insights["fundamentals"]): Insights => ({
    ticker: "AAA",
    fundamentals,
    analyst: {
      recommendation: null, analyst_count: null, target_low: null, target_mean: null, target_high: null,
      current_price: null,
    },
    score: { ticker: "AAA", total: null, buckets: [] },
    news: [],
  });
  const cell = (html: string, k: string) => html.split(`<div class="k">${k}</div>`)[1].split("</div>")[0];
  it("reads in the currency of the statements, not of the quote", () => {
    const html = renderToStaticMarkup(
      <InsightsPanel
        data={data({ currency: "USD", market_cap: 2e9, free_cash_flow: 9e9, free_cash_flow_currency: "JPY" })}
      />,
    );
    expect(cell(html, "Market cap")).toContain("$2");
    expect(cell(html, "Free cash flow")).toMatch(/¥9/);
  });
  it("falls back to the quote's currency", () => {
    const html = renderToStaticMarkup(<InsightsPanel data={data({ currency: "EUR", free_cash_flow: 9e9 })} />);
    expect(cell(html, "Free cash flow")).toMatch(/€9/);
  });
});
