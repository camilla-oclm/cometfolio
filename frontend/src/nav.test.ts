import { describe, expect, it } from "vitest";

import { NAV, NAV_GROUPS, opensOnWelcome, pageLabel } from "./nav";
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

describe("the welcome page", () => {
  it("is a new book's front door and leaves the other pages reachable", () => {
    expect(opensOnWelcome(true, "/")).toBe(true);
    expect(opensOnWelcome(true, "/dashboard")).toBe(true);
    expect(opensOnWelcome(true, "/settings")).toBe(false);
    expect(opensOnWelcome(true, "/welcome")).toBe(false); // no redirect to itself
    expect(opensOnWelcome(false, "/dashboard")).toBe(false);
  });

  it("has a name although it is not in the menu", () => {
    expect(NAV.some((n) => n.to === "/welcome")).toBe(false);
    expect(pageLabel("/welcome")).toBe("Welcome");
    expect(pageLabel("/tax")).toBe("Tax");
    expect(pageLabel("/nowhere")).toBeUndefined();
  });
});
