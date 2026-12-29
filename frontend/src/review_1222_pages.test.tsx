// @vitest-environment jsdom
// The pages group of the 2026-12-22 code review, checked in a (jsdom) DOM:
// late answers, what stays on screen during a reload, and the small fixes.
import { act, ReactElement } from "react";
import { createRoot, Root } from "react-dom/client";
import { MemoryRouter, useSearchParams } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "./api/client";

vi.mock("./components/Chart", () => ({ default: () => <div>chart</div> }));
vi.mock("./components/technicalChart", () => ({ buildTechnicalChartOption: () => ({}) }));
// Panels with their own reads that these tests are not about.
vi.mock("./components/InsightsPanel", () => ({
  default: (p: { quotePrice?: number }) => <p>insights at {p.quotePrice ?? "-"}</p>,
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  // Every read nobody stubbed stays pending: no network in a test.
  for (const key of Object.keys(api) as (keyof typeof api)[]) {
    vi.spyOn(api, key as "quote").mockImplementation(() => new Promise(() => {}));
  }
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

/** A stubbed read that the test answers when it likes. */
function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: Error) => void;
  const promise = new Promise<T>((ok, no) => {
    resolve = ok;
    reject = no;
  });
  return { promise, resolve, reject };
}
const stub = (name: keyof typeof api, fn: (...args: any[]) => Promise<unknown>) =>
  vi.spyOn(api, name as "quote").mockImplementation(fn as never);

let go: (params: Record<string, string>) => void = () => {};
function Nav() {
  const [, set] = useSearchParams();
  go = set;
  return null;
}
async function mount(el: ReactElement, url = "/") {
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={[url]}>
        <Nav />
        {el}
      </MemoryRouter>,
    );
  });
}
const text = () => host.textContent ?? "";
const button = (label: string | RegExp) =>
  [...host.querySelectorAll("button")].find((b) =>
    typeof label === "string" ? b.textContent === label : label.test(b.textContent ?? ""),
  )!;
const click = async (el: Element) => {
  await act(async () => {
    (el as HTMLElement).click();
  });
};
async function type(el: Element, value: string) {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
}

describe("B11: the trade form's quoted price", () => {
  async function form() {
    const { default: TransactionForm } = await import("./components/TransactionForm");
    vi.useFakeTimers();
    await mount(<TransactionForm onSaved={() => {}} />);
    const ticker = host.querySelector("input")!;
    const price = () => host.querySelector<HTMLInputElement>('input[placeholder="Execution price"], input[placeholder="Cash received"]')!;
    return { ticker, price };
  }
  const wait = () => act(async () => void (await vi.advanceTimersByTimeAsync(700)));
  const quote = (price: number) => ({ price, currency: "USD" });

  it("drops the answer for a ticker no longer in the field", async () => {
    const first = deferred<unknown>();
    stub("quote", (t) => (t === "AA" ? first.promise : new Promise(() => {})));
    const { ticker, price } = await form();
    await type(ticker, "AA");
    await wait();
    await type(ticker, "AAB");
    await act(async () => first.resolve(quote(5)));
    expect(price().value).toBe("");
    expect(text()).not.toContain("now 5");
  });

  it("clears an untouched price when the ticker or the type changes", async () => {
    stub("quote", async (t) => (t === "AAA" ? quote(12) : quote(7)));
    const { ticker, price } = await form();
    await type(ticker, "AAA");
    await wait();
    expect(price().value).toBe("12");
    await type(ticker, "BBB");
    expect(price().value).toBe("");
    await wait();
    expect(price().value).toBe("7");
    await type(host.querySelector("select")!, "DIVIDEND");
    expect(price().value).toBe("");
  });

  it("never touches a typed price", async () => {
    stub("quote", async () => quote(12));
    const { ticker, price } = await form();
    await type(price(), "9.5");
    await type(ticker, "AAA");
    await wait();
    await type(host.querySelector("select")!, "DIVIDEND");
    expect(price().value).toBe("9.5");
  });
});

describe("F1: Research never shows the old ticker under the new one", () => {
  const analysis = (ticker: string, price: number) => ({
    ticker,
    overall: "neutral",
    signals: [],
    quote: { price, currency: "USD", day_change_pct: 1 },
  });

  it("drops the old chart and price at once, and keeps them across a period switch", async () => {
    const { default: Research } = await import("./pages/Research");
    stub("analysis", (t, period) =>
      t === "AAA" && period === "1y" ? Promise.resolve(analysis("AAA", 111)) : new Promise(() => {}),
    );
    await mount(<Research />, "/research?ticker=AAA");
    expect(text()).toContain("AAA — signal summary");
    await act(async () => go({ ticker: "AAA", period: "6mo" }));
    expect(text()).toContain("AAA — signal summary");
    await act(async () => go({ ticker: "BBB", period: "6mo" }));
    expect(text()).not.toContain("signal summary");
    expect(text()).not.toContain("111");
  });
});

describe("F3: a comma is a decimal comma unless it groups thousands", () => {
  it("reads typed amounts like the importer", async () => {
    const { parseAmount } = await import("./components/DepositCalculator");
    expect(parseAmount("250,50")).toBe(250.5);
    expect(parseAmount("1.500,50")).toBe(1500.5);
    expect(parseAmount("1,500")).toBe(1500);
    expect(parseAmount("1,500.50")).toBe(1500.5);
    expect(parseAmount("1,234,567")).toBe(1234567);
    expect(parseAmount("0,125")).toBe(0.125);
    expect(parseAmount("12,34,5")).toBeUndefined();
  });

  it("is used for a theme's cap and a watchlist zone", async () => {
    const { parseCap } = await import("./components/ThemesCard");
    const { parseZoneDraft } = await import("./pages/Watchlist");
    expect(parseCap("12,5 %")).toBe(12.5);
    expect(parseZoneDraft("1,500-1,600")).toEqual([1500, 1600]);
    expect(parseZoneDraft("12,5 to 13")).toEqual([12.5, 13]);
  });
});

describe("G24: the Plan vs actual axis names the local day", () => {
  it("east of UTC, a midnight tick is that day", async () => {
    vi.stubEnv("TZ", "Europe/Rome");
    try {
      const { trackOption } = await import("./pages/Goal");
      const label = trackOption([]).xAxis.axisLabel.formatter(new Date(2026, 0, 15).getTime());
      expect(label).toContain("15");
    } finally {
      vi.unstubAllEnvs();
    }
  });
});

const goalReport = () => ({
  base_currency: "USD",
  config: {
    target_amount: 1000, target_date: null, schedule: [], expected_return_pct: 8.3, inflation_pct: null,
  },
  progress_pct: 10, total_wealth: 100, current_value: 100, cash_total: null,
  outside: { count: 0, total: 0, assets: [], unconverted: [] },
  cash_flows: { net: 0, avg_monthly_net: null, months_active: 0, deposited: 0, withdrawn: 0 },
  invested_pnl: 0, realized_return: null, required: null, reached: false, eta: {},
  eta_log: [], projections: [{ month: "2027-01", expected: 1, deflator: 1 }],
  assumed_monthly_contribution: 0, plan_source: "monthly", plan_start: "2026-01-01",
  schedule: [], plan: null, track: null, plan_tracking: null, milestone: null, inflation: null,
  currency: null, pace: null, rsu_vest_value: null,
});

describe("Goal page", () => {
  async function page() {
    const { default: Goal } = await import("./pages/Goal");
    let reads = 0;
    stub("goal", () => (reads++ ? new Promise(() => {}) : Promise.resolve(goalReport())));
    stub("cashflows", async () => []);
    stub("updateGoal", async () => goalReport());
    await mount(<Goal />);
  }

  it("F2: stays on screen, half-typed input and all, while it reloads after a save", async () => {
    await page();
    const note = host.querySelector<HTMLInputElement>('input[placeholder="e.g. Savings account"]')!;
    await type(note, "half typed");
    await click(button("Save goal"));
    expect(text()).not.toContain("Loading goal");
    expect(note.isConnected).toBe(true);
    expect(note.value).toBe("half typed");
  });

  it("G27: rounds the rates in the projection caption", async () => {
    await page();
    expect(text()).toContain("5.3% / 8.3% / 11.3%");
  });
});

describe("F2: the Dashboard and the News mood panel", () => {
  it("the Dashboard keeps its figures during a refresh", async () => {
    const { default: Dashboard } = await import("./pages/Dashboard");
    let reads = 0;
    const summary = {
      base_currency: "USD", holdings_count: 1, total_value: 100, cash_total: null, realized_pnl: 0,
      unrealized_pnl: 0, dividends: 0, unpriced_count: 0, unpriced_tickers: [], unconverted_tickers: [],
      day_change: 0, day_change_pct: 0, total_cost: 100, unrealized_pnl_pct: 0,
    };
    stub("summary", () => (reads++ ? new Promise(() => {}) : Promise.resolve(summary)));
    stub("refreshQuotes", async () => ({}));
    await mount(<Dashboard />);
    await click(button("Refresh"));
    expect(text()).toContain("Total value$100.00");
  });

  it("the mood panel keeps the gauge while a sweep's end reloads it", async () => {
    const { MoodPanel, useMood } = await import("./pages/News");
    const Mood = (p: { reloadSignal: number }) => <MoodPanel mood={useMood(p.reloadSignal)} />;
    let reads = 0;
    const mood = {
      tickers: 2, label: null, avg_score: null, bullish: 0, neutral: 0, bearish: 0, unrated: 2,
      weighted_score: null, history: [], movers: [], flips: [], market: null, names: [],
      yours_week: null, market_week: null, trend: [],
    };
    stub("mood", () => (reads++ ? new Promise(() => {}) : Promise.resolve(mood)));
    await mount(<Mood reloadSignal={0} />);
    await mount(<Mood reloadSignal={1} />);
    expect(reads).toBe(2);
    expect(text()).toContain("2 tracked tickers");
  });
});

describe("G25: the scorecard's extraction progress", () => {
  it("asks again after a failed poll, and stops when the page closes", async () => {
    const { ScorecardPanel } = await import("./pages/Advisor");
    vi.useFakeTimers();
    let polls = 0;
    const status = (done: number) => ({ running: true, done, total: 9, new_calls: 0, remaining_unextracted: 9 });
    stub("extractStatus", () => {
      polls += 1;
      if (polls === 2) return Promise.reject(new Error("offline"));
      return Promise.resolve(status(polls));
    });
    await mount(<ScorecardPanel />);
    await act(async () => void (await vi.advanceTimersByTimeAsync(4100)));
    expect(text()).toContain("Extracting… 3/9");
    act(() => root.unmount());
    const seen = polls;
    await vi.advanceTimersByTimeAsync(10_000);
    expect(polls).toBe(seen);
    root = createRoot(host);
  });
});

describe("G26: a News action's result belongs to its ticker", () => {
  it("does not show under the ticker opened meanwhile", async () => {
    const { default: News } = await import("./pages/News");
    const stored = {
      total: 1, articles: [], briefs: [], unanalyzed: 1, sentiment: null,
      web_enabled: true, llm_enabled: true, llm_ready: true,
    };
    stub("news", async () => stored);
    const run = deferred<unknown>();
    stub("analyzeNews", () => run.promise);
    await mount(<News />, "/news?ticker=AAA");
    await click(button("Analyze sentiment"));
    await act(async () => go({ ticker: "BBB" }));
    await act(async () => run.resolve({ analyzed: 3, remaining: 0, failed: 0 }));
    expect(text()).not.toContain("Analyzed 3 articles");
    await act(async () => go({ ticker: "AAA" }));
    expect(text()).toContain("Analyzed 3 articles");
  });
});

describe("G27: tickers are encoded in links", () => {
  it("keeps a symbol with & whole", async () => {
    const { default: SentimentPanel } = await import("./components/SentimentPanel");
    stub("tickerSentiment", async () => ({ rollup: null, trail: [] }));
    await mount(<SentimentPanel ticker="A&B.NS" />);
    expect(host.querySelector("a")!.getAttribute("href")).toBe("/news?ticker=A%26B.NS");
  });
});

describe("G27: the plan guard", () => {
  it("refuses an emptied field instead of saving never-pause", async () => {
    const { ClaudeCard } = await import("./pages/SettingsPage");
    const save = stub("updateSettings", async () => ({}));
    const settings = {
      llm_enabled: true, claude_guard_session_pct: 80, claude_guard_week_pct: 85,
      claude_guard_pause_unreadable: false,
    };
    await mount(
      <ClaudeCard
        settings={settings as never}
        onSaved={() => {}}
        claude={{ status: null, error: null, loading: false, load: () => {} } as never}
      />,
    );
    await click(button(/^AI \(Claude Code\)/)); // the card is a row until it is opened
    await type(host.querySelector('input[type="number"]')!, "");
    await click(button("Save"));
    expect(save).not.toHaveBeenCalled();
    expect(text()).toContain("0 means never pause");
  });
});

describe("G28: the share card names the base currency", () => {
  it("offers the base currency's amounts, not euros", async () => {
    const { ShareModal } = await import("./components/ShareCard");
    const { setBaseCurrency } = await import("./format");
    setBaseCurrency("GBP");
    await mount(<ShareModal onClose={() => {}} />);
    expect(text()).toContain("£ amounts visible");
    setBaseCurrency("USD");
  });
});
