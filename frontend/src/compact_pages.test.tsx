// @vitest-environment jsdom
// The 2026-12-24 rework: a holding's own transactions, the closing price of a
// past day in the trade form, the month grid, the News list, Research's
// "Add to watchlist" and the import's new place.
import { readFileSync } from "node:fs";
import { act, ReactElement } from "react";
import { createRoot, Root } from "react-dom/client";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, Transaction } from "./api/client";
import { todayLocalISO } from "./format";

vi.mock("./components/Chart", () => ({ default: () => <div>chart</div> }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  // Every read nobody stubbed stays pending: no network in a test.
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
const mount = (el: ReactElement, url = "/") =>
  act(async () => root.render(<MemoryRouter initialEntries={[url]}>{el}</MemoryRouter>));
const text = () => host.textContent ?? "";
const button = (re: RegExp) =>
  [...host.querySelectorAll("button")].find((b) => re.test(b.textContent + " " + b.getAttribute("aria-label")))!;
const click = (el: Element) => act(async () => (el as HTMLElement).click());
async function type(el: Element, value: string) {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
}

const close = (over = {}) => ({
  ticker: "AAA", day: "2024-03-08", price: 51.5, currency: "USD", before_splits: [], after_splits: [], ...over,
});

describe("the trade form's price for a past day", () => {
  async function form(props = {}) {
    const { default: TransactionForm } = await import("./components/TransactionForm");
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    stub("quote", async () => ({ price: 60, currency: "USD" }));
    await mount(<TransactionForm forTicker="AAA" onSaved={() => {}} {...props} />);
    return {
      date: host.querySelector<HTMLInputElement>('input[type="date"]')!,
      price: () => host.querySelector<HTMLInputElement>('input[placeholder="Execution price"]')!,
    };
  }
  const wait = () => act(async () => void (await vi.advanceTimersByTimeAsync(700)));

  it("follows the date: today's price, then that day's close, then today's again", async () => {
    const asked = stub("pastClose", async () => close());
    const { date, price } = await form();
    await wait();
    expect(price().value).toBe("60");
    await type(date, "2024-03-08");
    expect(price().value).toBe(""); // never the old day's price while it asks
    await wait();
    expect(asked).toHaveBeenCalledWith("AAA", "2024-03-08");
    expect(price().value).toBe("51.5");
    expect(text()).toContain("51.5 USD");
    await type(date, todayLocalISO());
    await wait();
    expect(price().value).toBe("60");
  });

  it("keeps a typed price when the date changes", async () => {
    stub("pastClose", async () => close());
    const { date, price } = await form();
    await wait();
    await type(price(), "49.9");
    await type(date, "2024-03-08");
    await wait();
    expect(price().value).toBe("49.9");
  });

  it("says which share count the price is on when the share has split since", async () => {
    stub("pastClose", async () => close({ price: 206, before_splits: ["4-for-1"] }));
    const { date } = await form();
    await type(date, "2024-03-08");
    await wait();
    expect(text()).toContain("before the 4-for-1 split");
  });

  it("does not ask for a year still being typed, and leaves the field empty without a close", async () => {
    const asked = stub("pastClose", async () => close({ day: null, price: null }));
    const { date, price } = await form();
    await type(date, "0202-03-08");
    await wait();
    expect(asked).not.toHaveBeenCalled();
    await type(date, "2024-03-08");
    await wait();
    expect(price().value).toBe("");
    expect(text()).toContain("no closing price found");
  });
});

describe("a holding's transactions", () => {
  const tx = (id: number, date: string, over: Partial<Transaction> = {}): Transaction => ({
    id, ticker: "AAA", type: "BUY", date, quantity: 2, price: 10, fees: 0, notes: "", created_at: date,
    currency: "USD", realized_pnl: null, realized_pnl_pct: null, since_pct: null, ...over,
  });

  it("lists only this ticker, newest first, five at a time", async () => {
    const { default: HoldingTransactions, transactionsOf } = await import("./components/HoldingTransactions");
    const rows = [
      tx(1, "2024-01-02"), tx(2, "2024-01-03"), tx(3, "2024-01-03"), tx(4, "2024-02-01"),
      tx(5, "2024-02-02"), tx(6, "2024-02-03"), tx(7, "2024-02-04", { ticker: "BBB" }),
    ];
    expect(transactionsOf(rows, "AAA").map((t) => t.id)).toEqual([6, 5, 4, 3, 2, 1]);
    await mount(<HoldingTransactions ticker="AAA" transactions={rows} onSaved={() => {}} onDelete={() => {}} />);
    expect(text()).toContain("Transactions (6)");
    expect(host.querySelectorAll("li")).toHaveLength(5);
    await click(button(/Show all 6/));
    expect(host.querySelectorAll("li")).toHaveLength(6);
  });

  it("adds a trade for this ticker without asking which, then closes the form", async () => {
    const { default: HoldingTransactions } = await import("./components/HoldingTransactions");
    const saved = vi.fn();
    const create = stub("createTransaction", async () => ({}));
    await mount(<HoldingTransactions ticker="AAA" transactions={[]} onSaved={saved} onDelete={() => {}} />);
    await click(button(/Add transaction/));
    expect(text()).not.toContain("Ticker");
    await type(host.querySelector('input[placeholder="Shares"]')!, "3");
    await type(host.querySelector('input[placeholder="Execution price"]')!, "12.5");
    await click(button(/^Add /));
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ ticker: "AAA", quantity: 3, price: 12.5 }));
    expect(saved).toHaveBeenCalled();
    expect(host.querySelector("form")).toBeNull();
  });

  it("edits a row in place and hands a delete to the page", async () => {
    const { default: HoldingTransactions } = await import("./components/HoldingTransactions");
    const row = tx(4, "2024-02-01");
    const gone = vi.fn();
    const update = stub("updateTransaction", async () => ({}));
    await mount(<HoldingTransactions ticker="AAA" transactions={[row]} onSaved={() => {}} onDelete={gone} />);
    await click(button(/Edit the BUY/));
    await click(button(/Save changes/));
    expect(update).toHaveBeenCalledWith(4, expect.objectContaining({ ticker: "AAA", date: "2024-02-01", price: 10 }));
    await click(button(/Delete the BUY/));
    expect(gone).toHaveBeenCalledWith(row);
  });
});

describe("the Calendar page", () => {
  const event = (date: string, over = {}) => ({
    date, kind: "macro", ticker: null, label: "CPI — release", held: false, est: false, ...over,
  });
  const feed = {
    window_days: 60, past_days: 60, today: "2024-02-14", start: "2024-01-01", end: "2024-03-31",
    events: [
      event("2024-01-31", { kind: "earnings", ticker: "AAA", label: "AAA reports" }),
      event("2024-02-20"),
      ...["AAA", "BBB", "CCC", "DDD"].map((t) => event("2024-02-22", { kind: "earnings", ticker: t, label: `${t} reports` })),
      event("2024-03-05", { label: "Jobs report — February" }),
    ],
  };
  async function page() {
    const { default: CalendarPage } = await import("./pages/CalendarPage");
    stub("calendar", async () => feed);
    await mount(<CalendarPage />);
  }
  const cell = (n: string) =>
    [...host.querySelectorAll(".cal-cell:not(.other)")].find((c) => c.querySelector(".cal-num")!.textContent === n)!;
  const side = () => host.querySelector(".cal-side")!.textContent!;

  it("opens on the server's month with today marked and what comes next beside it", async () => {
    await page();
    expect(host.querySelectorAll(".cal-cell")).toHaveLength(35);
    expect(host.querySelector('[aria-current="date"]')!.textContent).toContain("14");
    expect(cell("22").textContent).toContain("+2 more"); // four events, room for two and a count
    expect(side()).toContain("CPI — release");
  });

  it("shows a picked day in full, and goes back", async () => {
    await page();
    await click(cell("22"));
    expect(side()).toContain("DDD reports");
    expect(side()).not.toContain("CPI");
    await click(cell("22"));
    expect(side()).toContain("CPI");
  });

  it("moves month by month inside what the feed covers", async () => {
    await page();
    await click(button(/Next month/));
    expect(host.querySelector(".cal-head h2")!.textContent).toContain("2024");
    expect(cell("5").textContent).toContain("Jobs report");
    expect(button(/Next month/).disabled).toBe(true);
    await click(button(/Today/));
    expect(cell("20").textContent).toContain("CPI");
    await click(button(/Previous month/));
    expect(button(/Previous month/).disabled).toBe(true);
  });

  it("filters the grid and the list together", async () => {
    await page();
    await click(button(/^Macro/));
    expect(cell("22").tagName).toBe("DIV"); // nothing left that day: no button
    expect(cell("20").textContent).toContain("CPI");
  });
});

describe("the News page", () => {
  const stored = {
    total: 2, unanalyzed: 0, sentiment: null, briefs: [], web_enabled: true, llm_enabled: true, llm_ready: true,
    articles: [
      {
        id: 1, ticker: "MARKET", url: "https://example.com/a", title: "First headline", source: "www.example.com",
        published_at: "2024-05-09T12:00:00", fetched_at: "2024-05-09T12:00:00", excerpt: "Page text",
        sentiment: "bullish", sentiment_score: 0.4, sentiment_rationale: "The reading", sentiment_model: "m", analyzed_at: null,
      },
      {
        id: 2, ticker: "MARKET", url: "javascript:alert(1)", title: "Second headline", source: "x",
        published_at: "2024-05-08T12:00:00", fetched_at: "2024-05-08T12:00:00", excerpt: "Only the page text",
        sentiment: null, sentiment_score: null, sentiment_rationale: null, sentiment_model: null, analyzed_at: null,
      },
    ],
  };

  it("lists closed headlines by day and opens on the tapped ticker", async () => {
    const { default: News } = await import("./pages/News");
    const asked = stub("news", async () => stored);
    stub("knownTickers", async () => ({ holdings: ["AAA"], watchlist: ["AAA", "BBB"] }));
    await mount(<News />, "/news");
    const rows = [...host.querySelectorAll<HTMLDetailsElement>("details.news-row")];
    expect(rows.map((r) => r.open)).toEqual([false, false]);
    expect(host.querySelectorAll(".news-day")).toHaveLength(2);
    expect(rows[0].querySelector("a")!.getAttribute("href")).toBe("https://example.com/a");
    expect(rows[1].querySelector("a")!.getAttribute("href") ?? "").not.toContain("javascript");
    expect(rows[1].textContent).toContain("Only the page text");
    expect(host.querySelectorAll(".news-chip")).toHaveLength(3); // the market and each ticker once
    expect(button(/Analyze sentiment/)).toBeUndefined(); // nothing left to rate
    await click(button(/BBB/));
    expect(asked).toHaveBeenLastCalledWith("BBB", expect.any(Number));
  });
});

describe("Research: add to the watchlist", () => {
  async function watch(ticker: string) {
    const { default: WatchButton } = await import("./components/WatchButton");
    stub("knownTickers", async () => ({ holdings: ["CCC"], watchlist: ["BBB"] }));
    await mount(<WatchButton ticker={ticker} />);
  }

  it("adds with one press and then links to the list", async () => {
    const add = stub("addWatchlist", async () => ({}));
    await watch("AAA");
    await click(button(/Add to watchlist/));
    expect(add).toHaveBeenCalledWith("AAA", null, "");
    expect(button(/Add to watchlist/)).toBeUndefined();
    expect(host.querySelector("a")!.getAttribute("href")).toBe("/watchlist");
  });

  it("does not offer a ticker that is already there", async () => {
    await watch("BBB");
    expect(host.querySelector("button")).toBeNull();
    expect(text()).toContain("On your watchlist");
  });

  it("says why when it fails, and can be pressed again", async () => {
    stub("addWatchlist", async () => Promise.reject(new Error("offline")));
    await watch("AAA");
    await click(button(/Add to watchlist/));
    expect(text()).toContain("offline");
    expect(button(/Add to watchlist/).disabled).toBe(false);
  });
});

describe("the statement import", () => {
  it("is in Settings, also before the settings are read, and no longer on Portfolio", async () => {
    const { default: SettingsPage } = await import("./pages/SettingsPage");
    await mount(<SettingsPage />, "/settings#import");
    expect(host.querySelector('#import input[type="file"]')).not.toBeNull();
    const { default: Portfolio } = await import("./pages/Portfolio");
    await mount(<Portfolio />, "/portfolio");
    expect(host.querySelector('input[type="file"]')).toBeNull();
  });
});

describe("adding a cash flow", () => {
  const cash = (over = {}) => ({
    has_flows: true, base_currency: "USD", total_base: 500, total_free_base: 500,
    positions: [{ currency: "USD", balance: 500, balance_base: 500, flows_in: 500, flows_out: 0, invested: 0,
      proceeds: 0, dividends: 0, reserved: 0, free: 500, incoming: 0 }],
    ...over,
  });

  async function panel(report: object, onChanged = vi.fn()) {
    const { CashPanel } = await import("./pages/Dashboard");
    await mount(<CashPanel report={report as never} onChanged={onChanged} />);
    return onChanged;
  }

  it("is a button on the Dashboard's cash panel that opens the form in place", async () => {
    const add = stub("addCashFlow", async () => ({}));
    const changed = await panel(cash());
    expect(host.querySelector("form")).toBeNull();
    await click(button(/^Add cash flow/));
    await type(host.querySelector('input[placeholder="e.g. 500"]')!, "250");
    await click(host.querySelector('button[type="submit"]')!);
    expect(add).toHaveBeenCalledWith(expect.objectContaining({ amount: 250, kind: "deposit", currency: "USD" }));
    expect(changed).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[role="status"]')!.textContent).toMatch(/^Added: deposit of \$250\.00 on /);
    expect(host.querySelector("form")).not.toBeNull(); // ready for the next one
    await click(button(/^Close/));
    expect(host.querySelector("form")).toBeNull();
  });

  it("is there before the first deposit too", async () => {
    await panel(cash({ has_flows: false, positions: [] }));
    expect(text()).toContain("No deposits recorded yet");
    await click(button(/^Add cash flow/));
    expect(host.querySelector("form")).not.toBeNull();
  });

  it("says nothing was added when the save fails", async () => {
    stub("addCashFlow", async () => Promise.reject(new Error("offline")));
    const changed = await panel(cash());
    await click(button(/^Add cash flow/));
    await type(host.querySelector('input[placeholder="e.g. 500"]')!, "250");
    await click(host.querySelector('button[type="submit"]')!);
    expect(text()).toContain("offline");
    expect(text()).not.toContain("Added:");
    expect(changed).not.toHaveBeenCalled();
  });
});

describe("where things are", () => {
  const source = (file: string) => readFileSync(new URL(file, import.meta.url), "utf8");

  it("has the Conduct card on Goal, not on Portfolio", () => {
    expect(source("./pages/Goal.tsx")).toContain("<ConductPanel />");
    expect(source("./pages/Portfolio.tsx")).not.toContain("ConductPanel");
  });

  // A folded panel is `hidden`; Income's grid layout kept it on screen.
  it("keeps what is hidden out of sight whatever its layout says", () => {
    expect(source("./styles.css")).toMatch(/\n\[hidden\] \{\s*display: none !important;\s*\}/);
  });
});

describe("adding a transaction where you are", () => {
  const fill = async (form: Element) => {
    await type(form.querySelector('input[placeholder="Shares"]')!, "2");
    await type(form.querySelector('input[placeholder="Execution price"]')!, "10");
    await click(form.querySelector('button[type="submit"]')!);
  };

  it("has a form of its own in the Transactions panel, also before the first one", async () => {
    const { default: Portfolio } = await import("./pages/Portfolio");
    stub("holdings", async () => []);
    const read = stub("transactions", async () => []);
    const create = stub("createTransaction", async () => ({}));
    stub("checkTicker", async () => ({ ticker: "AAA", known: true, suggestions: [] }));
    await mount(<Portfolio />, "/portfolio");
    await click(button(/^Transactions/)); // the panel is a row until it is opened
    expect(text()).toContain("No transactions yet");
    const panel = [...host.querySelectorAll(".phone-fold")].find((p) => /^Transactions/.test(p.textContent!))!;
    const inPanel = (re: RegExp) => [...panel.querySelectorAll("button")].find((b) => re.test(b.textContent!))!;
    await click(inPanel(/^Add transaction$/));
    expect(host.querySelectorAll("form .field input[type=date]")).toHaveLength(1); // not the one at the top as well
    await type(panel.querySelector('input[placeholder^="e.g. AAPL"]')!, "aaa");
    const before = read.mock.calls.length;
    await fill(panel.querySelector(".tx-list-form form")!);
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ ticker: "AAA", quantity: 2, price: 10 }));
    expect(read.mock.calls.length).toBeGreaterThan(before);
    expect(panel.querySelector(".tx-list-form")).not.toBeNull(); // open for the next one
    await click(inPanel(/^Close$/));
    expect(panel.querySelector(".tx-list-form")).toBeNull();
  });

  const watched = {
    id: 7, ticker: "PPP", name: "Example Co", currency: "USD", price: 10, day_change_pct: 0, target_price: null,
    to_target_pct: null, notes: "", zone_low: null, zone_high: null, to_zone_pct: null, invalidation: null,
    next_event: null, next_event_date: null, trend: null, rsi14: null, vs_sma200_pct: null, articles_7d: 0,
  };
  async function openRow() {
    const { default: Watchlist } = await import("./pages/Watchlist");
    let held: string[] = [];
    stub("watchlistQuotes", async () => [watched]);
    stub("knownTickers", async () => ({ holdings: held, watchlist: ["PPP"] }));
    const create = stub("createTransaction", async () => {
      held = ["PPP"];
      return {};
    });
    await mount(<Watchlist />, "/watchlist");
    await click(host.querySelector("[aria-expanded].row-expander, td [aria-expanded]")!);
    await click(button(/^Add transaction/));
    return create;
  }

  it("records a trade from a watched name's row, then says where the name went", async () => {
    const create = await openRow();
    expect(host.querySelector('.holding-tx-form input[placeholder^="e.g. AAPL"]')).toBeNull(); // the ticker is known
    await fill(host.querySelector(".holding-tx-form form")!);
    expect(create).toHaveBeenCalledWith(expect.objectContaining({ ticker: "PPP", type: "BUY", quantity: 2 }));
    expect(host.querySelector(".recorded-note")!.textContent).toContain("Transaction recorded for PPP");
    expect(host.querySelector(".recorded-note a")!.getAttribute("href")).toBe("/portfolio");
    expect(text()).toContain("Now held (1)");
    expect(host.querySelector(".holding-tx-form")).toBeNull();
  });

  it("can be cancelled without saying anything was recorded", async () => {
    const create = await openRow();
    await click(button(/^Cancel/));
    expect(create).not.toHaveBeenCalled();
    expect(host.querySelector(".holding-tx-form")).toBeNull();
    expect(host.querySelector(".recorded-note")).toBeNull();
    expect(button(/^Add transaction/)).toBeDefined();
  });
});
