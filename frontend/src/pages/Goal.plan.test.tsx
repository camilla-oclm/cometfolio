import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { EtaLogFold, outOfReachNote } from "./Goal";

describe("outOfReachNote", () => {
  it("says what is missing at the date when the planned steps don't reach it", () => {
    const text = outOfReachNote({ date: "2028-12", months: 24, monthly: null, shortfall: 84600 });
    expect(text).toMatch(/84,600\.00 short of the target in .*2028/);
  });
  it("is silent when an amount gets there, when none is needed and without a date", () => {
    expect(outOfReachNote({ date: "2028-12", months: 24, monthly: 1575 })).toBe("");
    expect(outOfReachNote({ date: "2028-12", months: 24, monthly: 0 })).toBe("");
    expect(outOfReachNote(null)).toBe("");
  });
});

describe("EtaLogFold", () => {
  it("shows each month in the currency it was logged in", () => {
    const row = (month: string, currency: string) => ({
      month,
      logged_on: `${month}-01`,
      currency,
      wealth: 2000,
      target_amount: 50000,
      planned_monthly: 100,
      pace_monthly: 90,
      eta_plan_months: 480,
      eta_plan_date: "2066-01",
      eta_pace_months: null,
      eta_pace_date: null,
    });
    const html = renderToStaticMarkup(<EtaLogFold rows={[row("2026-11", "USD"), row("2026-12", "EUR")]} />);
    const [december, november] = html.split("<tr>").slice(-2);
    expect(december).toContain("€2,000.00");
    expect(december).toContain("€100.00/mo");
    expect(december).toContain("€90.00/mo");
    expect(november).toContain("$2,000.00");
    expect(november).not.toContain("€");
  });
});
