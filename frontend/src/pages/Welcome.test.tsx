// @vitest-environment jsdom
// The welcome page: nothing in it is required, each step saves on its own, and
// Claude Code is not started before the reader asks for it.
import { act, ReactElement } from "react";
import { createRoot, Root } from "react-dom/client";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { api, Settings } from "../api/client";
import { onSettingsSaved } from "../settingsEvent";
import Welcome from "./Welcome";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
let server: Partial<Settings>;
let told: Settings[];
let stop: () => void;
beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  // Every call nobody stubbed stays pending: no network in a test.
  for (const key of Object.keys(api) as (keyof typeof api)[])
    vi.spyOn(api, key as "quote").mockImplementation(() => new Promise(() => {}));
  server = {
    base_currency: "USD", supported_currencies: ["USD", "EUR"], benchmark: "SPY",
    alphavantage_configured: false, llm_enabled: false, welcome: true,
  };
  stub("settings", async () => ({ ...server }));
  stub("checkTicker", async (ticker: string) => ({ ticker, known: true, suggestions: [] }));
  stub("updateSettings", async (patch: Partial<Settings> & { welcome_done?: boolean; alphavantage_api_key?: string }) => {
    const { welcome_done, alphavantage_api_key, ...rest } = patch;
    Object.assign(server, rest);
    if (welcome_done) server.welcome = false;
    if (alphavantage_api_key) server.alphavantage_configured = true;
    return { ...server };
  });
  told = [];
  stop = onSettingsSaved((s) => told.push(s));
});
afterEach(() => {
  stop();
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

const stub = (name: keyof typeof api, fn: (...args: any[]) => Promise<unknown>) =>
  vi.spyOn(api, name as "quote").mockImplementation(fn as never);
const last = () => told[told.length - 1];
const text = () => host.textContent ?? "";
const button = (re: RegExp) => [...host.querySelectorAll("button")].find((b) => re.test(b.textContent ?? ""))!;
const click = (el: Element) => act(async () => (el as HTMLElement).click());
async function type(el: Element, value: string) {
  const proto = el instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? "change" : "input", { bubbles: true }));
  });
}
function Where(): ReactElement {
  return <output>{useLocation().pathname}</output>;
}
const where = () => host.querySelector("output")!.textContent;
const open = () =>
  act(async () =>
    root.render(
      <MemoryRouter initialEntries={["/welcome"]}>
        <Welcome />
        <Where />
      </MemoryRouter>,
    ),
  );

describe("leaving the welcome page", () => {
  it.each([/^Skip$/, /^Open the dashboard$/])("%s closes it for good and tells the shell", async (which) => {
    await open();
    await click(button(which));
    expect(api.updateSettings).toHaveBeenCalledWith({ welcome_done: true });
    expect(last().welcome).toBe(false);
    expect(where()).toBe("/dashboard");
  });

  it("stays and says why when that cannot be saved", async () => {
    stub("updateSettings", async () => Promise.reject(new Error("offline")));
    await open();
    await click(button(/^Open the dashboard$/));
    expect(where()).toBe("/welcome");
    expect(text()).toContain("offline");
    expect(button(/^Open the dashboard$/).disabled).toBe(false);
  });

  it("saves nothing when it was opened again from Settings", async () => {
    server.welcome = false;
    await open();
    expect(button(/^Skip$/)).toBeUndefined();
    await click(button(/^Open the dashboard$/));
    expect(api.updateSettings).not.toHaveBeenCalled();
    expect(where()).toBe("/dashboard");
  });
});

describe("currency and benchmark", () => {
  const selects = () => [...host.querySelectorAll("select")];

  it("saves the currency of a new book at once and tells the shell", async () => {
    await open();
    await type(selects()[0], "EUR");
    expect(api.updateSettings).toHaveBeenCalledWith({ base_currency: "EUR" });
    expect(host.querySelector('[role="dialog"]')).toBeNull();
    expect(last().base_currency).toBe("EUR");
    await type(selects()[1], "URTH");
    expect(api.updateSettings).toHaveBeenLastCalledWith({ benchmark: "URTH" });
  });

  it("asks first when the book already holds something", async () => {
    server.welcome = false;
    stub("baseCurrencyImpact", async () => ({ base_currency: "USD", items: [{ key: "goal", label: "Goal target", value: 5 }] }));
    await open();
    await type(selects()[0], "EUR");
    expect(api.updateSettings).not.toHaveBeenCalled();
    expect(host.querySelector('[role="dialog"]')!.textContent).toContain("goal target (5)");
  });
});

describe("Claude", () => {
  const status = (over = {}) => ({
    installed: true, logged_in: true, version: "2.0", plan: "max", usage: null, plan_meters: null,
    today: { date: "", calls: 0, cost_usd: 0, by_model: {} }, ...over,
  });

  it("shows the notice and starts nothing until asked", async () => {
    const asked = stub("claudeStatus", async () => status());
    await open();
    expect(text()).toContain("Anthropic's terms don't say clearly");
    expect(asked).not.toHaveBeenCalled();
    expect(button(/Switch the AI on/)).toBeUndefined();
    await click(button(/Look for Claude Code/));
    expect(asked).toHaveBeenCalledTimes(1);
    expect(server.llm_enabled).toBe(false); // found is not yet switched on
    await click(button(/Switch the AI on/));
    expect(api.updateSettings).toHaveBeenCalledWith({ llm_enabled: true });
    expect(button(/Switch the AI off/)).toBeDefined();
  });

  it.each([
    [{ installed: false, logged_in: false }, "not on the computer that runs the app"],
    [{ logged_in: false }, "not signed in"],
  ])("says what is missing (%o)", async (over, says) => {
    stub("claudeStatus", async () => status(over));
    await open();
    await click(button(/Look for Claude Code/));
    expect(text()).toContain(says);
    expect(text()).toContain("cometfolio claude");
    expect(button(/Switch the AI on/)).toBeUndefined();
    expect(button(/Look again/)).toBeDefined();
  });
});

describe("the other steps", () => {
  it("saves the earnings key", async () => {
    await open();
    await type(host.querySelector('input[type="password"]')!, " demo-key ");
    await click(button(/^Save$/));
    expect(api.updateSettings).toHaveBeenCalledWith({ alphavantage_api_key: "demo-key" });
    expect(text()).toContain("Key saved");
  });

  it("counts a trade, and the book no longer opens here", async () => {
    stub("createTransaction", async () => {
      server.welcome = false;
      return {};
    });
    await open();
    expect(text()).toContain("Nothing yet");
    await type(host.querySelector('input[placeholder^="e.g. AAPL"]')!, "aaa");
    await type(host.querySelector('input[placeholder="Shares"]')!, "2");
    await type(host.querySelector('input[placeholder="Execution price"]')!, "10");
    await click(button(/^Add$/));
    expect(api.createTransaction).toHaveBeenCalledWith(expect.objectContaining({ ticker: "AAA", quantity: 2, price: 10 }));
    expect(text()).toContain("1 recorded");
    expect(last().welcome).toBe(false);
  });

  it("offers the statement import", async () => {
    await open();
    expect(host.querySelector('input[type="file"]')).not.toBeNull();
  });
});
