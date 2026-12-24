// @vitest-environment jsdom
// What two people who had never seen the app stumbled over (2026-12-24): each
// block is one of their findings.
import { act, ReactElement } from "react";
import { createRoot, Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { adviceLine } from "./adviceLine";
import { AdviceCall, Analysis, api, GoalReport, TodayQuote, Transaction, WatchlistRow } from "./api/client";
import { windowLabel } from "./contribution";
import { DELETED_KEPT, deletedTransactions, forgetDeleted, rememberDeleted, restorable } from "./deletedTransactions";
import { SAVED_MS, savedNotes, say } from "./savedNotes";

vi.mock("./components/Chart", () => ({ default: () => <div>chart</div> }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  localStorage.clear();
  // Every call nobody stubbed stays pending: no network in a test.
  for (const key of Object.keys(api) as (keyof typeof api)[])
    vi.spyOn(api, key as "quote").mockImplementation(() => new Promise(() => {}));
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const stub = (name: keyof typeof api, fn: (...args: any[]) => Promise<unknown>) =>
  vi.spyOn(api, name as "quote").mockImplementation(fn as never);
const mount = (el: ReactElement) => act(async () => root.render(<MemoryRouter>{el}</MemoryRouter>));
const text = () => host.textContent ?? "";
const button = (re: RegExp) =>
  [...host.querySelectorAll("button")].find((b) => re.test(b.textContent || b.getAttribute("aria-label") || ""))!;
const click = (el: Element) => act(async () => (el as HTMLElement).click());
const type = (el: Element, value: string) =>
  act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event("input", { bubbles: true }));
  });
const said = () => savedNotes.get().map((n) => n.message);

const tx = (id: number, over: Partial<Transaction> = {}): Transaction => ({
  id, ticker: "AAA", type: "BUY", date: "2024-01-02", quantity: 2, price: 10, fees: 1, notes: "n",
  created_at: `2024-01-02T10:00:0${id % 10}`, currency: "USD", realized_pnl: null, realized_pnl_pct: null,
  since_pct: null, ...over,
});

describe("a name nobody quotes", () => {
  async function form(known: boolean | null, props = {}) {
    const { default: TransactionForm } = await import("./components/TransactionForm");
    const check = stub("checkTicker", async (ticker: string) => ({
      ticker, known, suggestions: known ? [] : [{ symbol: "EXM", name: "Example Inc.", exchange: "", type: "EQUITY" }],
    }));
    const create = stub("createTransaction", async () => ({}));
    await mount(<TransactionForm onSaved={() => {}} {...props} />);
    const fill = async () => {
      const name = host.querySelector('input[placeholder^="e.g. AAPL"]');
      if (name) await type(name, "example");
      await type(host.querySelector('input[placeholder="Shares"]')!, "2");
      await type(host.querySelector('input[placeholder="Execution price"]')!, "10");
      await click(host.querySelector('button[type="submit"]')!);
    };
    return { check, create, fill };
  }

  it("is not saved, and the likely ticker is one press away", async () => {
    const { check, create, fill } = await form(false);
    await fill();
    expect(create).not.toHaveBeenCalled();
    expect(text()).toContain("EXAMPLE is not a ticker with a price");
    await click(button(/^EXM/));
    expect(host.querySelector<HTMLInputElement>('input[placeholder^="e.g. AAPL"]')!.value).toBe("EXM");
    expect(text()).not.toContain("is not a ticker");
    check.mockImplementation((async (ticker: string) => ({ ticker, known: true, suggestions: [] })) as never);
    await click(host.querySelector('button[type="submit"]')!);
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ ticker: "EXM" }));
  });

  it("can be recorded anyway, for a share that is gone", async () => {
    const { create, fill } = await form(false);
    await fill();
    await click(host.querySelector('.error-note input[type="checkbox"]')!);
    await click(host.querySelector('button[type="submit"]')!);
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ ticker: "EXAMPLE" }));
  });

  it("is asked about while it is typed, once", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const { check, create, fill } = await form(false);
    await type(host.querySelector('input[placeholder^="e.g. AAPL"]')!, "example");
    await act(async () => void (await vi.advanceTimersByTimeAsync(700)));
    expect(check).toHaveBeenCalledTimes(1);
    await fill();
    expect(check).toHaveBeenCalledTimes(1);
    expect(create).not.toHaveBeenCalled();
  });

  it("does not stop a trade when Yahoo cannot be asked", async () => {
    const { create, fill } = await form(null);
    await fill();
    expect(create).toHaveBeenCalledTimes(1);
  });

  it("is not asked about a holding's own ticker", async () => {
    const { check, create, fill } = await form(false, { forTicker: "AAA" });
    await fill();
    expect(check).not.toHaveBeenCalled();
    expect(create).toHaveBeenCalledTimes(1);
  });
});

describe("saved, in words", () => {
  it("shows a line for a while", () => {
    vi.useFakeTimers();
    say("one");
    vi.advanceTimersByTime(SAVED_MS / 2);
    say("two");
    expect(said()).toEqual(expect.arrayContaining(["one", "two"]));
    vi.advanceTimersByTime(SAVED_MS / 2);
    expect(said()).not.toContain("one");
    expect(said()).toContain("two");
    vi.advanceTimersByTime(SAVED_MS);
    expect(said()).not.toContain("two");
  });

  it("names the trade that was added and the one that was changed", async () => {
    const { default: TransactionForm } = await import("./components/TransactionForm");
    stub("createTransaction", async () => ({}));
    stub("updateTransaction", async () => ({}));
    await mount(<TransactionForm forTicker="AAA" onSaved={() => {}} />);
    await type(host.querySelector('input[placeholder="Shares"]')!, "2");
    await type(host.querySelector('input[placeholder="Execution price"]')!, "10");
    await click(host.querySelector('button[type="submit"]')!);
    expect(said()[said().length - 1]).toMatch(/^Added: purchase of 2 AAA at 10 on /);
    await mount(<TransactionForm key="edit" initial={tx(1, { type: "SELL" })} onSaved={() => {}} />);
    await click(host.querySelector('button[type="submit"]')!);
    expect(said()[said().length - 1]).toMatch(/^Saved: sale of 2 AAA at 10 on .*2024/);
  });
});

describe("putting a deleted transaction back", () => {
  it("remembers the last ones and leaves out what is still in the log", () => {
    for (let i = 1; i <= DELETED_KEPT + 3; i++) rememberDeleted(localStorage, tx(i, { created_at: `t${i}` }));
    const kept = deletedTransactions(localStorage);
    expect(kept).toHaveLength(DELETED_KEPT);
    expect(kept[0].id).toBe(DELETED_KEPT + 3);
    expect(restorable(kept, [kept[0]])).toHaveLength(DELETED_KEPT - 1); // undone: still in the log
    expect(restorable(kept, [{ ...kept[0], created_at: "later" }])).toHaveLength(DELETED_KEPT); // its id, given out again
    forgetDeleted(localStorage, kept[0]);
    expect(deletedTransactions(localStorage)).toHaveLength(DELETED_KEPT - 1);
    localStorage.setItem("portfolio.deletedTransactions", "{broken");
    expect(deletedTransactions(localStorage)).toEqual([]);
  });

  it("restores it with one press, then it leaves the list", async () => {
    const { default: DeletedTransactions } = await import("./components/DeletedTransactions");
    const create = stub("createTransaction", async () => ({}));
    const again = vi.fn();
    rememberDeleted(localStorage, tx(1, { type: "SELL", advice_call_id: 4 }));
    await mount(<DeletedTransactions log={[]} onRestored={again} />);
    expect(text()).toContain("Recently deleted (1)");
    await click(button(/^Restore$/));
    expect(create).toHaveBeenCalledWith({
      ticker: "AAA", type: "SELL", date: "2024-01-02", quantity: 2, price: 10, fees: 1, notes: "n",
      allow_oversell: true, advice_call_id: 4,
    });
    expect(again).toHaveBeenCalledTimes(1);
    expect(deletedTransactions(localStorage)).toEqual([]);
  });

  it("keeps it when that fails", async () => {
    const { default: DeletedTransactions } = await import("./components/DeletedTransactions");
    stub("createTransaction", async () => Promise.reject(new Error("offline")));
    rememberDeleted(localStorage, tx(1));
    await mount(<DeletedTransactions log={[]} onRestored={() => {}} />);
    await click(button(/^Restore$/));
    expect(text()).toContain("offline");
    expect(deletedTransactions(localStorage)).toHaveLength(1);
  });
});

describe("Goal gives one verdict", () => {
  const track = (gap: number, months = 13): GoalReport["track"] =>
    ({ months_elapsed: months, gap, outside_change: 0 }) as GoalReport["track"];
  const pt = (on_plan: boolean) =>
    ({
      on_plan, actual_monthly: 300, planned_monthly: 800, window_planned_monthly: 800, window_months: 3,
      monthly_gap: 500, shortfall: 1500, slip_months: -51, eta_actual: { months: 100, date: "2035-07-01" },
      eta_planned: { months: 151, date: "2039-10-01" }, pace_monthly: 1500, pace_ratio: 1.89,
      this_month_net: 0, this_month_planned: 800, this_month_remaining: 800,
    }) as unknown as NonNullable<GoalReport["plan_tracking"]>;

  it.each([
    [500, false, "You are ahead of your plan by $500.00. Only your recent deposits are lower than planned", false],
    [500, true, "You are ahead of your plan by $500.00. Your deposits are on plan", false],
    [-500, false, "You are behind your plan by $500.00. Your recent deposits are lower than planned", true],
    [-500, true, "You are behind your plan by $500.00. Your deposits are on plan", false],
  ])("gap %d, deposits on plan %s", async (gap, on, says, warns) => {
    const { PlanTrackingPanel } = await import("./pages/Goal");
    await mount(<PlanTrackingPanel pt={pt(on)} schedule={[]} track={track(gap)} />);
    expect(text()).toContain(says);
    expect(host.querySelector(".warn-note") !== null).toBe(warns);
    expect(text()).toContain("51 months earlier than planned");
    expect(text().includes("Catch-up deposit")).toBe(warns); // nothing to catch up on when ahead
  });

  it("says nothing about the whole plan in its first month", async () => {
    const { PlanTrackingPanel } = await import("./pages/Goal");
    await mount(<PlanTrackingPanel pt={pt(true)} schedule={[]} track={track(500, 0.4)} />);
    expect(text()).not.toContain("ahead of your plan");
  });
});

describe("an adviser's call that is already met", () => {
  const call = (action: string, size_hint: string) => ({ ticker: "AAA", action, size_hint }) as AdviceCall;
  const at = (weight_pct: number | null) => ({ weight_pct }) as TodayQuote;

  it("says so for a trim and for a buy, and only for a share of the holdings", async () => {
    const { alreadyMet } = await import("./components/CallActions");
    expect(alreadyMet(call("trim", "to 10%"), at(8.2))?.text).toBe("already at 8.2%");
    expect(alreadyMet(call("trim", "to 10%"), at(10.4))).toBeNull();
    expect(alreadyMet(call("buy", "to ~20%"), at(22.3))?.text).toBe("already at 22.3%");
    expect(alreadyMet(call("buy", "to ~20%"), at(12))).toBeNull();
    expect(alreadyMet(call("buy", "to ~20%"), at(null))).toBeNull(); // not held
    expect(alreadyMet(call("trim", "half"), at(1))).toBeNull();
  });
});

describe("the buy zone's bell", () => {
  const row = (over: Partial<WatchlistRow> = {}) =>
    ({ id: 1, ticker: "AAA", currency: "USD", zone_low: 90, zone_high: 95, zone_alert_id: null,
      zone_alert_triggered_at: null, ...over }) as WatchlistRow;

  it.each([
    [row(), "createAlert", { ticker: "AAA", rule: "PRICE_BELOW", threshold: 95, notes: "Buy zone" }],
    [row({ zone_alert_id: 7 }), "deleteAlert", 7],
    [row({ zone_alert_id: 7, zone_alert_triggered_at: "2024-01-02T10:00:00" }), "rearmAlert", 7],
  ] as const)("turns on, off and on again", async (r, method, arg) => {
    const { ZoneBell } = await import("./pages/Watchlist");
    const sent = stub(method, async () => ({}));
    const again = vi.fn();
    await mount(<ZoneBell row={r} reload={again} onError={() => {}} />);
    await click(host.querySelector("button")!);
    expect(sent).toHaveBeenCalledWith(arg);
    expect(again).toHaveBeenCalledTimes(1);
  });

  it("is not there without a zone", async () => {
    const { ZoneBell } = await import("./pages/Watchlist");
    await mount(<ZoneBell row={row({ zone_low: null, zone_high: null })} reload={() => {}} onError={() => {}} />);
    expect(host.querySelector("button")).toBeNull();
  });
});

describe("the Calendar says what is missing", () => {
  async function page(configured: boolean) {
    const { default: CalendarPage } = await import("./pages/CalendarPage");
    stub("calendar", async () => ({
      window_days: 60, past_days: 60, today: "2024-02-14", start: "2024-01-01", end: "2024-03-31",
      events: [{ date: "2024-02-20", kind: "macro", ticker: null, label: "CPI", held: false, est: false }],
    }));
    stub("settings", async () => ({ alphavantage_configured: configured }));
    await mount(<CalendarPage />);
  }

  it("under All too, and not under Dividends, which has its own words", async () => {
    await page(false);
    expect(text()).toContain("earnings dates are missing here");
    await click(button(/^Dividends$/));
    expect(text()).not.toContain("earnings dates are missing here");
    expect(text()).toContain("No dividend dates known yet");
  });

  it("not with the key set", async () => {
    await page(true);
    expect(text()).not.toContain("earnings dates are missing here");
  });
});

describe("small readings", () => {
  it("names the years when a period spans two", () => {
    expect(windowLabel("2025-11-24", "2026-12-23")).toBe("24 Nov 2025 to 23 Dec 2026");
    expect(windowLabel("2026-01-05", "2026-11-17")).toBe("5 Jan to 17 Nov");
  });

  it("labels only the chart levels that have room, and names the small charts", async () => {
    const { buildTechnicalChartOption, labelled } = await import("./components/technicalChart");
    const level = (l: number) => ({ level: l, touches: 2 });
    expect([...labelled([level(100), level(103), level(112)], 100)]).toEqual([100, 112]);
    const option = buildTechnicalChartOption({
      dates: ["a", "b"], candles: [[100, 110, 90, 120], [110, 105, 100, 190]], volume: [1, 2],
      support: [level(100), level(101)], resistance: [level(150)], sma20: [], sma50: [], sma200: [], bb_upper: [],
      bb_lower: [], rsi14: [], macd: [], macd_signal: [], macd_hist: [],
    } as unknown as Analysis);
    const lines = (option.series[0] as { markLine: { data: { label: { show?: boolean } }[] } }).markLine.data;
    expect(lines.map((l) => l.label.show !== false)).toEqual([true, false, true]);
    expect(option.title.map((t) => t.text)).toEqual(["Volume", "RSI(14)", "MACD"]);
  });
});

describe("the dashed line in one sentence", () => {
  const book = (over = {}) => ({
    since: "2024-09-25", shadow_pct: -12.8, actual_pct: -9.8, benchmark_pct: -4.5, calls: 9,
    applied: [{}, {}] as never, ...over,
  });

  it("says who did better, by how much, and what it counts", () => {
    const line = adviceLine(book(), "S&P 500");
    expect(line).toContain("would have left you 3.0 points worse off (-12.8% instead of -9.8%; S&P 500 -4.5%)");
    expect(line).toContain("Counts the 2 of 9 suggestions that name an amount to trade.");
    expect(adviceLine(book({ shadow_pct: 1, actual_pct: 0.5, benchmark_pct: null }), "x")).toContain("0.5 points better off (+1.0% instead of +0.5%)");
    expect(adviceLine(book({ shadow_pct: 1, actual_pct: 1 }), "x")).toContain("made no difference");
    expect(adviceLine(book({ shadow_pct: null }), "x")).toContain("Too early to compare");
  });
});

describe("the words", () => {
  it("speaks of one adviser, and of suggestions instead of calls, where a reader looks first", async () => {
    const { NAV } = await import("./nav");
    expect(NAV.find((n) => n.to === "/advisor")!.label).toBe("Adviser");
    const { openStatus } = await import("./components/CallRegistry");
    const at = (act_by: string | null, followed = "no") => openStatus({ act_by, followed } as AdviceCall, "2024-03-06").text;
    expect([at("2024-03-08"), at("2024-03-06"), at("2024-03-01"), at("2024-03-08", "order")]).toEqual([
      "2 trading days left", "act today", "too late · not done", "order placed",
    ]);
  });
});
