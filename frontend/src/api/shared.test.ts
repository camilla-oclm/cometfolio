import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { shareFetch } from "./shared";

describe("shareFetch: one request for the readers that mount together", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-11-14T10:00:00"));
  });
  afterEach(() => vi.useRealTimers());

  it("three readers at once make one request and all get its answer", async () => {
    const loader = vi.fn().mockResolvedValue({ holdings: ["AAPL"] });
    const shared = shareFetch(loader);
    const [a, b, c] = await Promise.all([shared(), shared(), shared()]);
    expect(loader).toHaveBeenCalledTimes(1);
    expect(a).toEqual({ holdings: ["AAPL"] });
    expect(b).toBe(a);
    expect(c).toBe(a);
  });

  it("asks again once the short window has passed, so a new ticker shows up", async () => {
    const loader = vi.fn().mockResolvedValueOnce(1).mockResolvedValueOnce(2);
    const shared = shareFetch(loader, 2000);
    expect(await shared()).toBe(1);
    vi.advanceTimersByTime(1000);
    expect(await shared()).toBe(1);
    expect(loader).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(1500);
    expect(await shared()).toBe(2);
    expect(loader).toHaveBeenCalledTimes(2);
  });

  it("does not keep a failure: the next reader tries again", async () => {
    const loader = vi.fn().mockRejectedValueOnce(new Error("down")).mockResolvedValueOnce("ok");
    const shared = shareFetch(loader);
    await expect(shared()).rejects.toThrow("down");
    expect(await shared()).toBe("ok");
    expect(loader).toHaveBeenCalledTimes(2);
  });
});
