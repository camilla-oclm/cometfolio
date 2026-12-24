// @vitest-environment jsdom
// Router behaviour the app relies on, checked in a (jsdom) DOM so it holds
// across react-router majors: the redirects, the query string kept in the
// address, and the route-change flush of pending deletes (stage 8).
import { Suspense } from "react";
import { createRoot, Root } from "react-dom/client";
import { act } from "react";
import { MemoryRouter, useLocation, useNavigate, useSearchParams } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import AppRoutes from "./AppRoutes";
import { useDeleteLifecycle } from "./components/UndoToasts";
import { deletes } from "./pendingDeletes";

// Pages are stubs: this is about routing, not about what a page fetches.
for (const [file, name] of Object.entries({
  Dashboard: "dashboard", Portfolio: "portfolio", Watchlist: "watchlist", Research: "research",
  News: "news", CalendarPage: "calendar", Advisor: "advisor", Risk: "risk", Goal: "goal",
  Tax: "tax", SettingsPage: "settings", Welcome: "welcome",
})) {
  vi.doMock(`./pages/${file}`, () => ({ default: () => <p>page:{name}</p> }));
}

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let host: HTMLDivElement;
let root: Root;
beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});
afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.restoreAllMocks();
});

function Where() {
  const l = useLocation();
  return <output data-testid="where">{l.pathname + l.search}</output>;
}
const where = () => host.querySelector("output")!.textContent;

async function mount(url: string) {
  await act(async () => {
    root.render(
      <MemoryRouter initialEntries={[url]}>
        <Suspense fallback={<p>loading</p>}>
          <AppRoutes />
        </Suspense>
        <Where />
      </MemoryRouter>,
    );
  });
  // Lazy pages resolve on a later tick; the first one of a run can take longer.
  for (let i = 0; i < 100 && !host.textContent!.includes("page:"); i++)
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
}

describe("routes and redirects", () => {
  it.each([
    ["/", "/dashboard", "dashboard"],
    ["/alerts", "/watchlist", "watchlist"],
    ["/nonsense", "/dashboard", "dashboard"],
    ["/analysis", "/research", "research"],
    ["/insights?ticker=AAPL", "/research?ticker=AAPL", "research"],
    ["/analysis?ticker=AAPL&x=1", "/research?ticker=AAPL&x=1", "research"],
    ["/research?ticker=MSFT", "/research?ticker=MSFT", "research"],
    ["/portfolio?type=buy&q=ab", "/portfolio?type=buy&q=ab", "portfolio"],
    ["/tax", "/tax", "tax"],
    ["/settings", "/settings", "settings"],
    ["/welcome", "/welcome", "welcome"],
  ])("%s lands on %s", async (from, to, page) => {
    await mount(from);
    expect(where()).toBe(to);
    expect(host.textContent).toContain(`page:${page}`);
  });
});

describe("query string kept in the address", () => {
  function Filter() {
    const [params, setParams] = useSearchParams();
    return (
      <>
        <p>type:{params.get("type") ?? "none"}</p>
        <button onClick={() => setParams({ type: "sell" }, { replace: true })}>set</button>
        <button onClick={() => setParams({})}>clear</button>
      </>
    );
  }

  it("setSearchParams rewrites the address and reads back", async () => {
    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={["/portfolio?type=buy"]}>
          <Filter />
          <Where />
        </MemoryRouter>,
      );
    });
    expect(host.textContent).toContain("type:buy");
    const [set, clear] = Array.from(host.querySelectorAll("button"));
    await act(async () => set.click());
    expect(where()).toBe("/portfolio?type=sell");
    expect(host.textContent).toContain("type:sell");
    await act(async () => clear.click());
    expect(where()).toBe("/portfolio");
    expect(host.textContent).toContain("type:none");
  });
});

describe("pending deletes are flushed when the route changes", () => {
  function Shell() {
    useDeleteLifecycle();
    const go = useNavigate();
    return (
      <>
        <button id="a" onClick={() => go("/portfolio")}>a</button>
        <button id="b" onClick={() => go("/portfolio?type=buy")}>b</button>
        <button id="c" onClick={() => go("/news")}>c</button>
      </>
    );
  }

  it("flushes on a new path, not on a query-only change", async () => {
    const flush = vi.spyOn(deletes, "flush").mockImplementation(() => {});
    await act(async () => {
      root.render(
        <MemoryRouter initialEntries={["/dashboard"]}>
          <Shell />
        </MemoryRouter>,
      );
    });
    const routeCalls = () => flush.mock.calls.filter((c) => c[0] === "route").length;
    const first = routeCalls(); // the effect also runs once on mount
    await act(async () => (host.querySelector("#a") as HTMLElement).click());
    expect(routeCalls()).toBe(first + 1);
    await act(async () => (host.querySelector("#b") as HTMLElement).click());
    expect(routeCalls()).toBe(first + 1); // same path, new query: no flush
    await act(async () => (host.querySelector("#c") as HTMLElement).click());
    expect(routeCalls()).toBe(first + 2);
  });
});
