import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { STALE_MS, FetchState, fetchReducer, isStale, watchVisibility } from "./useFetch";

const empty: FetchState<{ n: number }> = {
  data: null,
  loading: true,
  refreshing: false,
  error: null,
  updatedAt: null,
};

describe("fetchReducer: a background reload keeps the data on screen", () => {
  const loaded: FetchState<{ n: number }> = {
    ...empty,
    data: { n: 1 },
    loading: false,
    updatedAt: 1000,
  };

  it("a silent start does not raise `loading` (no spinner swap) and keeps the data", () => {
    const next = fetchReducer(loaded, { type: "start", silent: true, clear: false });
    expect(next.loading).toBe(false);
    expect(next.refreshing).toBe(true);
    expect(next.data).toEqual({ n: 1 });
  });

  it("a normal start still raises `loading`, as before", () => {
    const next = fetchReducer(loaded, { type: "start", silent: false, clear: false });
    expect(next.loading).toBe(true);
    expect(next.data).toEqual({ n: 1 });
  });

  it("a change of inputs clears the old entity's data", () => {
    const next = fetchReducer(loaded, { type: "start", silent: false, clear: true });
    expect(next.data).toBeNull();
  });

  it("a silent failure keeps the data, shows no error and keeps the old time", () => {
    const next = fetchReducer(loaded, { type: "fail", silent: true, message: "boom" });
    expect(next.error).toBeNull();
    expect(next.data).toEqual({ n: 1 });
    expect(next.updatedAt).toBe(1000);
    expect(next.refreshing).toBe(false);
  });

  it("a normal failure reports the error", () => {
    const next = fetchReducer(loaded, { type: "fail", silent: false, message: "boom" });
    expect(next.error).toBe("boom");
    expect(next.loading).toBe(false);
  });

  it("identical data keeps the same object, so nothing downstream re-runs or resets", () => {
    const after = fetchReducer(loaded, { type: "ok", data: { n: 1 }, at: 5000 });
    expect(after.data).toBe(loaded.data);
    expect(after.updatedAt).toBe(5000);
    const changed = fetchReducer(loaded, { type: "ok", data: { n: 2 }, at: 5000 });
    expect(changed.data).toEqual({ n: 2 });
  });
});

describe("isStale", () => {
  it("is false under five minutes and true after", () => {
    expect(isStale(1000, 1000 + STALE_MS - 1)).toBe(false);
    expect(isStale(1000, 1000 + STALE_MS + 1)).toBe(true);
  });
  it("is false when nothing has loaded yet (the first load is not a reload)", () => {
    expect(isStale(null, 10 ** 12)).toBe(false);
  });
});

/** A stand-in for `document`: a visibility state and its event. */
function fakeDoc() {
  const listeners = new Set<() => void>();
  return {
    visibilityState: "visible" as "visible" | "hidden",
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
    fire() {
      listeners.forEach((fn) => fn());
    },
    count: () => listeners.size,
  };
}

describe("watchVisibility", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-11-14T14:00:00"));
  });
  afterEach(() => vi.useRealTimers());

  it("reloads on return to the page when the data is older than five minutes", () => {
    const doc = fakeDoc();
    const reload = vi.fn();
    const loadedAt = Date.now();
    watchVisibility(doc, () => ({ updatedAt: loadedAt, busy: false }), reload);
    vi.advanceTimersByTime(STALE_MS + 1000);
    doc.visibilityState = "hidden";
    doc.fire();
    expect(reload).not.toHaveBeenCalled();
    doc.visibilityState = "visible";
    doc.fire();
    expect(reload).toHaveBeenCalledTimes(1);
  });

  it("does not reload when the data is under five minutes old", () => {
    const doc = fakeDoc();
    const reload = vi.fn();
    const loadedAt = Date.now();
    watchVisibility(doc, () => ({ updatedAt: loadedAt, busy: false }), reload);
    vi.advanceTimersByTime(STALE_MS - 5000);
    doc.fire();
    expect(reload).not.toHaveBeenCalled();
  });

  it("does not stack a second reload while one is under way", () => {
    const doc = fakeDoc();
    const reload = vi.fn();
    watchVisibility(doc, () => ({ updatedAt: 0, busy: true }), reload);
    doc.fire();
    doc.fire();
    expect(reload).not.toHaveBeenCalled();
  });

  it("stops listening when cleaned up", () => {
    const doc = fakeDoc();
    const stop = watchVisibility(doc, () => ({ updatedAt: 0, busy: false }), vi.fn());
    expect(doc.count()).toBe(1);
    stop();
    expect(doc.count()).toBe(0);
  });
});
