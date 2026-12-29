// @vitest-environment jsdom
// The Dashboard stands still while it loads (2026-12-29): every box is there
// from the first paint, in its place, and as tall as it was last time.
import { act } from "react";
import { createRoot, Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "./api/client";
import { readHeight, saveHeight } from "./hooks/useHeldHeight";
import Dashboard from "./pages/Dashboard";

vi.mock("./components/Chart", () => ({ default: () => <div>chart</div> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SUMMARY = {
  base_currency: "USD", holdings_count: 1, total_value: 100, cash_total: 20, realized_pnl: 0,
  unrealized_pnl: 0, unrealized_pnl_pct: 0, unrealized_fx_pnl: 0, unrealized_price_pnl: 0, dividends: 3,
  day_change: 0, day_change_pct: 0, unpriced_count: 0, unpriced_tickers: [], unconverted_tickers: [],
};
const RISK = {
  themes: [{ id: 1, name: "Demo theme", color: 0, pct: 12, cap_pct: 10, tickers: ["AAA"], unpriced: [], unmatched: [] }],
  unthemed_pct: 88, unthemed: ["BBB"], sectors: [],
};
const WEEK = { articles: 10, good: 5, neutral: 3, bad: 2, net: 30, tone: "fairly good" };
const MOOD = { bullish: 2, neutral: 1, bearish: 0, yours_week: WEEK, market_week: { ...WEEK, net: -50, tone: "bad" } };
const LABELS = ["Total value", "Today", "Total P&L", "Return (XIRR)", "Unrealized P&L", "Dividends", "Risk theme", "News mood"];

let host: HTMLDivElement;
let root: Root;
const answer: Record<string, (v: unknown) => void> = {};
const refuse: Record<string, (e: Error) => void> = {};

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"], now: new Date("2026-12-29T12:00:00") }); // a Tuesday: "Today"
  localStorage.clear();
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  for (const key of Object.keys(api)) {
    const waiting = new Promise((ok, no) => {
      answer[key] = ok;
      refuse[key] = no;
    });
    waiting.catch(() => {});
    vi.spyOn(api, key as "quote").mockImplementation(() => waiting as never);
  }
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const show = () => act(async () => root.render(<MemoryRouter><Dashboard /></MemoryRouter>));
const give = (key: string, v: unknown) => act(async () => answer[key](v));
const labels = () => [...host.querySelectorAll(".stat-card .label")].map((e) => e.textContent);
const tile = (label: string) =>
  [...host.querySelectorAll(".stat-card")].find((e) => e.querySelector(".label")?.textContent === label)?.textContent;
const box = (cls: string) => host.querySelector<HTMLElement>(`.panel.${cls}`);

describe("the figures", () => {
  it("are eight tiles before any answer, and the same eight after each one", async () => {
    await show();
    expect(labels()).toEqual(LABELS);
    expect(tile("Total value")).toContain("…");
    for (const [key, v] of [["mood", MOOD], ["summary", SUMMARY], ["risk", RISK]] as const) {
      await give(key, v);
      expect(labels()).toEqual(LABELS);
    }
    expect(tile("Total value")).toContain("$120.00");
    expect(tile("Risk theme")).toContain("Demo theme · above 10.0% cap");
    expect(tile("News mood")).toContain("Fairly goodthis week · market: bad");
  });

  it("say so when there are no themes and no news, instead of going away", async () => {
    await show();
    await give("summary", SUMMARY);
    await give("risk", { ...RISK, themes: [] });
    await give("mood", { bullish: 0, neutral: 0, bearish: 0, yours_week: null, market_week: null });
    expect(labels()).toEqual(LABELS);
    expect(tile("Risk theme")).toContain("no themes set");
    expect(tile("News mood")).toContain("no news read yet");
  });

  it("say so when an answer fails", async () => {
    await show();
    await act(async () => refuse.risk(new Error("no")));
    expect(tile("Risk theme")).toContain("couldn't load");
    expect(tile("News mood")).toContain("…");
  });
});

describe("the panels", () => {
  it("keep last time's height until their own answer is in", async () => {
    saveHeight(localStorage, "allocation.wide", 110);
    saveHeight(localStorage, "today.wide", 208);
    await show();
    expect(box("allocation-panel")?.style.minHeight).toBe("110px");
    expect(box("today-panel")?.style.minHeight).toBe("208px");
    await give("risk", RISK);
    expect(box("allocation-panel")?.style.minHeight).toBe("");
    expect(box("today-panel")?.style.minHeight).toBe("208px");
  });

  it("draw no box for a panel that was not there last time", async () => {
    saveHeight(localStorage, "allocation.wide", 0);
    saveHeight(localStorage, "today.wide", 0);
    await show();
    expect(box("allocation-panel")).toBeNull();
    expect(box("today-panel")).toBeNull();
    await give("risk", RISK);
    expect(box("allocation-panel")).not.toBeNull();
  });

  it("do not claim there is no brief before the answer", async () => {
    await show();
    expect(box("brief-panel")?.textContent).not.toContain("One Button writes it");
    await give("dailyBrief", { brief: null, llm_enabled: false, llm_ready: false });
    expect(box("brief-panel")?.textContent).toContain("One Button writes it");
  });
});

describe("the remembered heights", () => {
  it("are kept one by one, and a broken or blocked storage gives none", () => {
    saveHeight(localStorage, "a", 100.4);
    saveHeight(localStorage, "b", 0);
    expect(["a", "b", "c"].map((n) => readHeight(localStorage, n))).toEqual([100, 0, null]);
    for (const junk of ["{", "null", "[1]", '{"a":"100"}', '{"a":-4}', '{"a":99999}']) {
      localStorage.setItem("portfolio.heights", junk);
      expect(readHeight(localStorage, "a")).toBeNull();
    }
    const blocked = {
      getItem: () => { throw new Error("denied"); },
      setItem: () => { throw new Error("denied"); },
    };
    expect(readHeight(blocked, "a")).toBeNull();
    expect(() => saveHeight(blocked, "a", 1)).not.toThrow();
  });
});
