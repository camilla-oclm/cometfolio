import { describe, expect, it } from "vitest";

import { NAV, NAV_GROUPS } from "./nav";
import { pageTitle } from "./txRules";

describe("the sidebar and the phone's More drawer", () => {
  it("has the Tax page under Plan, after the Goal", () => {
    const plan = NAV_GROUPS.find((g) => g.label === "Plan")!;
    expect(plan.items.map((i) => i.to)).toEqual(["/risk", "/goal", "/tax"]);
    expect(plan.items[2]).toEqual({ to: "/tax", label: "Tax", icon: "tax" });
  });

  it("gives the page its tab title", () => {
    const tax = NAV.find((n) => "/tax".startsWith(n.to))!;
    expect(pageTitle(tax.label)).toBe("Tax · Cometfolio");
  });
});
