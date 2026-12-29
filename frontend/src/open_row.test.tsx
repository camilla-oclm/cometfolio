// @vitest-environment jsdom
// A press on a row of Portfolio or Watchlist opens its details in place; only
// what looks like a link or a button leads to Research (2026-12-29).
import { act, ReactElement } from "react";
import { createRoot, Root } from "react-dom/client";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "./api/client";
import AlertsPanel from "./components/AlertsPanel";
import Portfolio from "./pages/Portfolio";
import Watchlist from "./pages/Watchlist";

vi.mock("./components/Chart", () => ({ default: () => <div>chart</div> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  for (const key of Object.keys(api)) vi.spyOn(api, key as "quote").mockImplementation(() => new Promise(() => {}));
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

const stub = (name: keyof typeof api, v: unknown) => vi.spyOn(api, name as "quote").mockResolvedValue(v as never);
const Where = () => <output>{useLocation().pathname}</output>;
const mount = (el: ReactElement, url: string) =>
  act(async () => root.render(<MemoryRouter initialEntries={[url]}>{el}<Where /></MemoryRouter>));
const where = () => host.querySelector("output")!.textContent;
const click = (el: Element) => act(async () => (el as HTMLElement).click());
const rows = () => [...host.querySelectorAll<HTMLTableRowElement>("tr.clickable")];
const open = () => rows().map((r) => r.querySelector(".row-expander")!.getAttribute("aria-expanded"));

const holding = (ticker: string, name: string) => ({
  ticker, name, currency: "USD", quantity: 2, avg_cost: 10, cost_basis: 20, cost_basis_base: 20, last_price: 12,
  last_close: 12, day_change_pct: 0, market_value: 24, unrealized_pnl: 4, unrealized_pnl_pct: 20, price_pnl: 4,
  fx_pnl: 0, xirr_pct: 5, xirr_annualized: false, weight_pct: 50, sector: null, next_earnings: null,
});
const watched = (id: number, ticker: string, name: string | null) => ({
  id, ticker, name, currency: "USD", price: 10, day_change_pct: 0, target_price: null, to_target_pct: null, notes: "",
  zone_low: null, zone_high: null, to_zone_pct: null, invalidation: null, next_event: null, next_event_date: null,
  trend: null, rsi14: null, vs_sma200_pct: null, articles_7d: 0,
});

describe.each([
  ["/portfolio", async () => {
    stub("holdings", [holding("AAA", "Example One"), holding("BBB", "Example Two")]);
    stub("transactions", []);
    await mount(<Portfolio />, "/portfolio");
  }],
  ["/watchlist", async () => {
    stub("watchlistQuotes", [watched(1, "AAA", "Example One"), watched(2, "BBB", "Example Two")]);
    stub("knownTickers", { holdings: [], watchlist: ["AAA", "BBB"] });
    await mount(<Watchlist />, "/watchlist");
  }],
])("a row of %s", (page, show) => {
  it("opens where it is pressed, one at a time, and closes on a second press", async () => {
    await show();
    const row = (t: string) => rows().find((r) => r.cells[0].textContent!.includes(t))!;
    const at = (t: string) => rows().indexOf(row(t));
    await click(row("AAA").cells[0]);
    expect(where()).toBe(page);
    expect(open()[at("AAA")]).toBe("true");
    expect(host.querySelector(".open-row-head")!.textContent).toContain("Example One");
    await click(row("BBB").cells[1]);
    expect([open()[at("AAA")], open()[at("BBB")]]).toEqual(["false", "true"]);
    expect(host.querySelectorAll(".open-row-head")).toHaveLength(1);
    await click(row("BBB").querySelector(".row-expander")!); // the arrow does the same, once
    expect(open()).toEqual(["false", "false"]);
    expect(where()).toBe(page);
  });

  it("leads to Research by the button in the details", async () => {
    await show();
    expect(host.querySelector('.table-wrap a[href^="/research"]')).toBeNull();
    await click(rows()[0]);
    const link = [...host.querySelectorAll("a.button")].find((a) => a.textContent === "Open research")!;
    expect(link.getAttribute("href")).toMatch(/^\/research\?ticker=(AAA|BBB)$/);
    await click(link);
    expect(where()).toBe("/research");
  });
});

it("an alert's row leads nowhere by itself: its ticker is the link", async () => {
  stub("alerts", [{
    id: 1, ticker: "AAA", name: "Example One", currency: "USD", rule: "PRICE_BELOW", threshold: 9, price: 10,
    day_change_pct: 0, to_trigger_pct: -10, triggered_at: null, triggered_price: null, seen_at: null, notes: "",
    repeat: false, session_only: false, watchlist_item_id: null, advice_call_id: null,
  }]);
  await mount(<AlertsPanel />, "/watchlist");
  const row = host.querySelector(".alerts-table tbody tr")!;
  await click(row);
  expect(where()).toBe("/watchlist");
  expect(row.querySelector("td a")!.getAttribute("href")).toBe("/research?ticker=AAA");
});
