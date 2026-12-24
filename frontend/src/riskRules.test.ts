import { describe, expect, it } from "vitest";

import { annualizedLine } from "./riskRules";

describe("annualizedLine (review C7)", () => {
  it("is left out when it repeats the return above it (a one-year window)", () => {
    expect(annualizedLine(252, 12.3, 12.3)).toBeUndefined();
    expect(annualizedLine(251, 12.3, 12.31)).toBeUndefined();
    expect(annualizedLine(400, 20, 20)).toBeUndefined(); // same figure, whatever the length
  });

  it("is left out when it rounds to the same figure as the return", () => {
    expect(annualizedLine(120, 5.04, 5.0)).toBeUndefined();
  });

  it("says it for a shorter window, where it differs and is only a rough guide", () => {
    expect(annualizedLine(90, 4, 17.1)).toBe("≈ +17.10% annualized — rough under a year");
  });

  it("keeps the figure for a book older than a year, without the caveat", () => {
    expect(annualizedLine(610, 135.7, 42.5)).toBe("+42.50% a year, annualized");
  });

  it("says nothing without a figure", () => {
    expect(annualizedLine(90, 4, null)).toBeUndefined();
  });
});
