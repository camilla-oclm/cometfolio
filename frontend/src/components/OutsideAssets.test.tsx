import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { GoalReport, OtherAssetRow } from "../api/client";
import OutsideAssets from "./OutsideAssets";

// The undo store needs a client render; the list itself is what is under test.
vi.mock("../hooks/useDeletes", () => ({
  useVisible: <T,>(_kind: string, rows: T[]) => rows,
  deleteWithUndo: () => {},
}));

function asset(over: Partial<OtherAssetRow>): OtherAssetRow {
  return {
    id: 1,
    name: "Savings account",
    kind: "savings",
    currency: "USD",
    latest: { date: "2026-11-01", value: 2500 },
    values: [{ id: 1, date: "2026-11-01", value: 2500 }],
    base_value: 2500,
    ...over,
  };
}

function report(assets: OtherAssetRow[], unconverted: string[] = []): GoalReport {
  const total = assets.reduce((s, a) => s + (a.base_value ?? 0), 0);
  return {
    base_currency: "USD",
    current_value: 10000,
    cash_total: 500,
    broker_wealth: 10500,
    total_wealth: 10500 + total,
    outside: { total, count: assets.length, assets, unconverted },
  } as unknown as GoalReport;
}

describe("OutsideAssets", () => {
  it("lists a debt with a minus and an asset without", () => {
    const html = renderToStaticMarkup(
      <OutsideAssets
        g={report([
          asset({}),
          asset({ id: 2, name: "Car loan", kind: "debt", latest: { date: "2026-11-02", value: 3000 }, base_value: -3000, values: [{ id: 2, date: "2026-11-02", value: 3000 }] }),
        ])}
        onChanged={() => {}}
      />,
    );
    expect(html).toContain("Savings account");
    expect(html).toContain("Car loan");
    expect(html).toContain("−$3,000.00");
    expect(html).toContain("Debt");
    expect(html).toContain("Add a new value for Car loan");
    expect(html).toContain("Delete Car loan");
  });

  it("breaks total wealth into holdings, cash and outside", () => {
    const html = renderToStaticMarkup(<OutsideAssets g={report([asset({})])} onChanged={() => {}} />);
    expect(html).toContain("Holdings");
    expect(html).toContain("Cash");
    expect(html).toContain("Outside the broker");
    expect(html).toContain("Total wealth");
    expect(html).toContain("$13,000.00");
  });

  it("says which assets were left out for want of a rate", () => {
    const html = renderToStaticMarkup(
      <OutsideAssets
        g={report([asset({ id: 3, name: "Offshore", currency: "XYZ", base_value: null })], ["Offshore"])}
        onChanged={() => {}}
      />,
    );
    expect(html).toContain("Left out of the total, no exchange rate to USD yet: Offshore");
    expect(html).toContain("no rate to USD");
  });

  it("is a plain empty line when nothing is held outside", () => {
    const html = renderToStaticMarkup(<OutsideAssets g={report([])} onChanged={() => {}} />);
    expect(html).toContain("Nothing outside the broker yet.");
    expect(html).toContain("Add an asset or a debt");
  });
});
