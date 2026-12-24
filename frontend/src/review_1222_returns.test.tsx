// @vitest-environment jsdom
// The returns group of the 2026-12-22 code review: amounts with no exchange
// rate are named on the Dashboard, the way unpriced holdings are.
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { api } from "./api/client";
import Dashboard from "./pages/Dashboard";

vi.mock("./components/Chart", () => ({ default: () => <div>chart</div> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  for (const key of Object.keys(api) as (keyof typeof api)[]) {
    vi.spyOn(api, key as "quote").mockImplementation(() => new Promise(() => {}));
  }
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

it.each([
  [["CCC.T", "DDD.T"], "No exchange rate for CCC.T, DDD.T: realized gains and dividends left out."],
  [[], null],
])("G4: the Dashboard names what has no exchange rate (%s)", async (names, line) => {
  const summary = {
    base_currency: "USD", holdings_count: 1, total_value: 100, cash_total: null, realized_pnl: 0,
    unrealized_pnl: 0, unrealized_pnl_pct: 0, dividends: 0, day_change: 0, day_change_pct: 0,
    unpriced_count: 0, unpriced_tickers: [], unconverted_tickers: names,
  };
  vi.spyOn(api, "summary").mockResolvedValue(summary as never);
  await act(async () => {
    root.render(<MemoryRouter><Dashboard /></MemoryRouter>);
  });
  expect(host.textContent).toContain("Total value");
  if (line) expect(host.textContent).toContain(line);
  else expect(host.textContent).not.toContain("No exchange rate");
});
