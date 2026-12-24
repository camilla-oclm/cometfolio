import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { taxQuery } from "../api/client";
import type { TaxReport, TaxSale } from "../api/client";
import { TaxPicks } from "../pages/Tax";
import { csvHref, daysText, partLabel, picksDiffer, saleNotes, totalsLines } from "../tax";
import { TaxBody, TaxNotice, TaxSales } from "./TaxTables";

const noop = () => {};

function sale(over: Partial<TaxSale> = {}): TaxSale {
  return {
    transaction_id: 7,
    date: "2026-02-02",
    ticker: "AAA",
    currency: "USD",
    quantity: 12,
    quantity_matched: 12,
    fees: 3,
    price: 130,
    rate: 0.96,
    proceeds: 1557,
    cost: 1222,
    gain: 335,
    proceeds_tax: 1494.72,
    cost_tax: 999.6,
    gain_tax: 495.12,
    counted: true,
    acquired: null,
    held_since: null,
    days_held: null,
    lots: 2,
    unmatched_quantity: 0,
    unmatched_proceeds: null,
    unmatched_proceeds_tax: null,
    parts: [
      {
        kind: "lot", quantity: 10, acquired: "2025-01-06", held_since: "2025-01-06", days_held: 392,
        source: "BUY", lot_id: 1, rate_buy: 0.8, proceeds: 1297.5, cost: 1002, gain: 295.5,
        proceeds_tax: 1245.6, cost_tax: 801.6, gain_tax: 444,
      },
      {
        kind: "lot", quantity: 2, acquired: "2025-03-03", held_since: "2025-03-03", days_held: 336,
        source: "RSU", lot_id: 2, rate_buy: 0.9, proceeds: 259.5, cost: 220, gain: 39.5,
        proceeds_tax: 249.12, cost_tax: 198, gain_tax: 51.12,
      },
    ],
    flags: [],
    ...over,
  };
}

function report(over: Partial<TaxReport> = {}): TaxReport {
  return {
    year: 2026,
    method: "fifo",
    currency: "EUR",
    base_currency: "USD",
    defaults: { method: "average", currency: "EUR" },
    years: [2026, 2025],
    methods: ["average", "fifo"],
    currencies: ["USD", "EUR", "GBP"],
    sales: [sale()],
    dividends: [
      {
        ticker: "AAA", currency: "USD", count: 1, amount: 10, amount_tax: 9, left_out: 0,
        payments: [{ transaction_id: 9, date: "2026-03-02", ticker: "AAA", currency: "USD", amount: 10, rate: 0.9, amount_tax: 9, flags: [] }],
      },
    ],
    interest: [
      { id: 1, date: "2026-02-02", kind: "interest", currency: "EUR", amount: 2.5, rate: 1, amount_tax: 2.5, notes: "", flags: [] },
    ],
    fees: [
      { transaction_id: 7, date: "2026-02-02", ticker: "AAA", type: "SELL", currency: "USD", fees: 3, rate: 0.96, fees_tax: 2.88, flags: [] },
    ],
    splits: [],
    totals: {
      sales: {
        count: 1, counted: 1, left_out: 0, proceeds: 1494.72, cost: 999.6, gain: 495.12, gains: 495.12,
        losses: 0, unmatched_count: 0, unmatched_proceeds: 0, unmatched_left_out: 0,
      },
      dividends: { count: 1, amount: 9, left_out: 0 },
      interest: { count: 1, amount: 2.5, left_out: 0 },
      rewards: { count: 0, amount: 0, left_out: 0 },
      fees: { count: 1, amount: 2.88, left_out: 0 },
    },
    native_totals: [
      { currency: "EUR", sales: 0, proceeds: 0, cost: 0, gain: 0, dividends: 0, interest: 2.5, rewards: 0, fees: 0 },
      { currency: "USD", sales: 1, proceeds: 1557, cost: 1222, gain: 335, dividends: 10, interest: 0, rewards: 0, fees: 3 },
    ],
    ...over,
  };
}

describe("the Tax page's words", () => {
  it("says plainly what it is and what it does not know", () => {
    const html = renderToStaticMarkup(<TaxNotice />);
    expect(html).toContain("not the tax you owe");
    expect(html).toContain("converted at the rate of their own day");
    expect(html).toContain("against your broker&#x27;s");
    expect(html).toContain("Repurchase rules are not checked");
    expect(html).toContain("tax withheld on dividends is not known to the app");
  });

  it("days and lot labels", () => {
    expect(daysText(1)).toBe("1 day");
    expect(daysText(392)).toBe("392 days");
    expect(daysText(null)).toBe("—");
    expect(partLabel(sale().parts[1])).toBe("Lot bought 2025-03-03 (RSU, at its vest price)");
    expect(partLabel({ ...sale().parts[0], kind: "unmatched" })).toBe("Not in the book: cost unknown");
  });

  it("explains every flag on a sale", () => {
    const notes = saleNotes(
      sale({ flags: ["no_rate", "oversold", "split"], unmatched_quantity: 2 }),
      "EUR",
    );
    expect(notes[0]).toContain("No stored USD → EUR rate");
    expect(notes[1]).toContain("Sold 2 more than the book held");
    expect(notes[1]).toContain("cost is unknown");
    expect(notes[2]).toContain("split typed as extra shares");
  });

  it("the totals say what is in them, and the fees are not in the gain", () => {
    const lines = totalsLines(report());
    const labels = lines.map((l) => l.label);
    expect(labels).toContain("Net gain on sales");
    const fees = lines.find((l) => l.label.startsWith("Trade fees"))!;
    expect(fees.info).toBe(true);
    expect(fees.note).toContain("do not deduct them again");
    expect(lines.find((l) => l.label === "Sales proceeds (1 sale)")!.note).toContain("after the sell fees");
    expect(lines.find((l) => l.label === "Cost of the shares sold")!.note).toContain("buy fees included");
    expect(lines.find((l) => l.label.startsWith("Dividends"))!.note).toContain("tax withheld is not known");
  });

  it("names the shares sold beyond the book in the totals", () => {
    const r = report();
    r.totals.sales.unmatched_count = 1;
    r.totals.sales.unmatched_proceeds = 180;
    const line = totalsLines(r).find((l) => l.label === "Shares sold beyond the book")!;
    expect(line.value).toBe("€180.00");
    expect(line.note).toContain("cost unknown");
  });
});

describe("the CSV link and the saved picks", () => {
  it("asks for exactly what is on screen", () => {
    expect(csvHref(report())).toBe("/api/portfolio/tax?year=2026&method=fifo&currency=EUR&format=csv");
    expect(taxQuery({})).toBe("");
    expect(taxQuery({ year: 2025 })).toBe("?year=2025");
  });

  it("offers Save as default only when the picks differ", () => {
    expect(picksDiffer(report())).toBe(true);
    expect(picksDiffer(report({ method: "average" }))).toBe(false);
    const html = renderToStaticMarkup(
      <TaxPicks report={report()} onPick={noop} onSave={noop} saving={false} saveError={null} />,
    );
    expect(html).toContain(">Save as default</button>");
    expect(html).toContain('href="/api/portfolio/tax?year=2026&amp;method=fifo&amp;currency=EUR&amp;format=csv"');
    expect(html).toContain(">First in, first out<");
    expect(html).toContain(">Average cost<");
    const same = renderToStaticMarkup(
      <TaxPicks report={report({ method: "average" })} onPick={noop} onSave={noop} saving={false} saveError={null} />,
    );
    expect(same).not.toContain(">Save as default</button>");
  });

  it("keeps the year on screen in the list even with nothing in it", () => {
    const html = renderToStaticMarkup(
      <TaxPicks report={report({ year: 2020 })} onPick={noop} onSave={noop} saving={false} saveError={null} />,
    );
    expect(html).toContain('<option value="2020" selected="">2020</option>');
  });
});

describe("the tables", () => {
  it("shows a sale across two lots with a line per lot, in both currencies", () => {
    const html = renderToStaticMarkup(<TaxSales report={report()} />);
    expect(html).toContain("Sales (1)");
    expect(html).toContain("↳ Lot bought 2025-01-06");
    expect(html).toContain("↳ Lot bought 2025-03-03 (RSU, at its vest price)");
    expect(html).toContain("€1,494.72");      // proceeds in the tax currency
    expect(html).toContain("$1,557.00");      // and in the ticker's own
    expect(html).toContain("€495.12");
    expect(html).toContain("392 days");
    expect(html).toContain("2 lots");
  });

  it("shows an unmatched part's cost as unknown, never zero", () => {
    const s = sale({
      flags: ["oversold"],
      unmatched_quantity: 2,
      parts: [
        ...sale().parts,
        {
          kind: "unmatched", quantity: 2, acquired: null, held_since: null, days_held: null, source: "",
          lot_id: null, rate_buy: null, proceeds: 180, cost: null, gain: null, proceeds_tax: 172.8,
          cost_tax: null, gain_tax: null,
        },
      ],
    });
    const html = renderToStaticMarkup(<TaxSales report={report({ sales: [s] })} />);
    expect(html).toContain("Not in the book: cost unknown");
    expect(html).toContain(">unknown<");
    expect(html).not.toContain("€0.00");
  });

  it("an average-cost sale has one line and its held days from the average date", () => {
    const s = sale({
      lots: 1, days_held: 348, acquired: "2025-03-27", held_since: "2025-01-10",
      parts: [{ ...sale().parts[0], kind: "pool", quantity: 12, source: "", lot_id: null }],
    });
    const html = renderToStaticMarkup(<TaxSales report={report({ method: "average", sales: [s] })} />);
    expect(html).not.toContain("↳");
    expect(html).toContain("348 days");
    expect(html).toContain("average purchase date (2025-03-27, weighted by quantity); first bought 2025-01-10");
  });

  it("names a split typed as extra shares", () => {
    const html = renderToStaticMarkup(
      <TaxSales
        report={report({
          splits: [{
            ticker: "AAA", date: "2025-06-02", ratio: 2, label: "2-for-1", factor: 2, transaction_id: 3,
            trade_type: "BUY", trade_date: "2025-06-02", trade_quantity: 10, trade_price: 0.01,
          }],
        })}
      />,
    );
    expect(html).toContain("AAA: the 10 shares added on 2025-06-02 at 0.01 are read as the 2-for-1 split of 2025-06-02, not as a purchase.");
  });

  it("renders every table, and the empty ones say so", () => {
    const html = renderToStaticMarkup(<TaxBody report={report()} />);
    for (const title of ["Totals", "Sales (1)", "Dividends (1)", "Interest &amp; rewards (1)", "Trade fees (1)", "In each currency"]) {
      expect(html).toContain(title);
    }
    expect(html).toContain("Each payment (1)");
    const empty = renderToStaticMarkup(
      <TaxBody report={report({ sales: [], dividends: [], interest: [], fees: [], native_totals: [] })} />,
    );
    expect(empty).toContain("No sales in 2026.");
    expect(empty).toContain("No dividends recorded in 2026.");
    expect(empty).toContain("No interest or rewards recorded in 2026.");
    expect(empty).toContain("No trade fees in 2026.");
    expect(empty).not.toContain("In each currency");
  });

  it("a payment with no rate reads left out, not a converted zero", () => {
    const r = report();
    r.dividends[0].payments[0] = { ...r.dividends[0].payments[0], rate: null, amount_tax: null, flags: ["no_rate"] };
    r.dividends[0].left_out = 1;
    r.dividends[0].amount_tax = 0;
    const html = renderToStaticMarkup(<TaxBody report={r} />);
    expect(html).toContain("1 payment with no stored rate: left out");
    expect(html).toContain(">left out<");
  });
});
