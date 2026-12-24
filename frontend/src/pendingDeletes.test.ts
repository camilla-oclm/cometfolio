import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  DeleteRequest,
  SETTLE_MS,
  UNDO_MS,
  createDeleteStore,
  toastText,
  withoutHidden,
} from "./pendingDeletes";

function req(over: Partial<DeleteRequest> = {}): DeleteRequest & { send: ReturnType<typeof vi.fn> } {
  return {
    kind: "alert",
    id: 1,
    label: "AAA alert",
    send: vi.fn().mockResolvedValue(undefined),
    ...over,
  } as DeleteRequest & { send: ReturnType<typeof vi.fn> };
}

beforeEach(() => vi.useFakeTimers());
afterEach(() => vi.useRealTimers());

describe("pending deletes", () => {
  it("hides the row at once and says what was deleted", () => {
    const s = createDeleteStore();
    s.schedule(req());
    expect(s.isHidden("alert", 1)).toBe(true);
    expect(s.hiddenIds("alert")).toEqual(new Set([1]));
    expect(s.getView().pending.map(toastText)).toEqual(["Deleted AAA alert"]);
  });

  it("sends once when the 10 seconds run out", async () => {
    const s = createDeleteStore();
    const r = req({ onSent: vi.fn() });
    s.schedule(r);
    vi.advanceTimersByTime(UNDO_MS - 1);
    expect(r.send).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(r.send).toHaveBeenCalledTimes(1);
    expect(r.send).toHaveBeenCalledWith(false);
    await vi.advanceTimersByTimeAsync(0);
    expect(r.onSent).toHaveBeenCalledTimes(1);
    expect(s.getView().pending).toEqual([]); // the toast is gone
    expect(s.isHidden("alert", 1)).toBe(true); // the row stays hidden while it settles
    await vi.advanceTimersByTimeAsync(SETTLE_MS);
    expect(s.isHidden("alert", 1)).toBe(false);
    expect(r.send).toHaveBeenCalledTimes(1);
  });

  it("undo sends nothing, now or later, and puts the row back", () => {
    const s = createDeleteStore();
    const r = req();
    s.schedule(r);
    vi.advanceTimersByTime(2000);
    s.undo("alert:1");
    expect(s.isHidden("alert", 1)).toBe(false);
    vi.advanceTimersByTime(UNDO_MS * 2);
    s.flush("route");
    s.flush("leaving");
    expect(r.send).not.toHaveBeenCalled();
  });

  it("flush sends at once with keepalive when the page is going away, and the timer then does nothing", () => {
    const s = createDeleteStore();
    const a = req({ id: 1 });
    const b = req({ id: 2, kind: "note", label: "note" });
    s.schedule(a);
    s.schedule(b);
    s.flush("leaving");
    expect(a.send).toHaveBeenCalledWith(true);
    expect(b.send).toHaveBeenCalledWith(true);
    vi.advanceTimersByTime(UNDO_MS * 3);
    s.flush("leaving"); // a second page event
    expect(a.send).toHaveBeenCalledTimes(1);
    expect(b.send).toHaveBeenCalledTimes(1);
  });

  it("a route flush is an ordinary request, and undo after it does nothing", () => {
    const s = createDeleteStore();
    const r = req();
    s.schedule(r);
    s.flush("route");
    expect(r.send).toHaveBeenCalledWith(false);
    s.undo("alert:1");
    expect(s.isHidden("alert", 1)).toBe(true);
    expect(r.send).toHaveBeenCalledTimes(1);
  });

  it("scheduling the same row twice does not send twice", () => {
    const s = createDeleteStore();
    const r = req();
    s.schedule(r);
    s.schedule(r);
    vi.advanceTimersByTime(UNDO_MS);
    expect(r.send).toHaveBeenCalledTimes(1);
  });

  it("two pending deletes are independent", async () => {
    const s = createDeleteStore();
    const a = req({ id: 1 });
    const b = req({ id: 2 });
    s.schedule(a);
    vi.advanceTimersByTime(UNDO_MS / 2);
    s.schedule(b);
    vi.advanceTimersByTime(UNDO_MS / 2); // a's time is up, b's is not
    expect(a.send).toHaveBeenCalledTimes(1);
    expect(b.send).not.toHaveBeenCalled();
    s.undo("alert:2");
    vi.advanceTimersByTime(UNDO_MS);
    expect(b.send).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(0);
    expect(s.isHidden("alert", 1)).toBe(true);
    expect(s.isHidden("alert", 2)).toBe(false);
  });

  it("a failed send brings the row back, reports the error and shows a notice", async () => {
    const s = createDeleteStore();
    const onError = vi.fn();
    const r = req({ send: vi.fn().mockRejectedValue(new Error("Not found")), onError });
    s.schedule(r);
    vi.advanceTimersByTime(UNDO_MS);
    await vi.advanceTimersByTimeAsync(0);
    expect(onError).toHaveBeenCalledWith("Not found");
    expect(s.isHidden("alert", 1)).toBe(false);
    expect(s.getView().notices.map((n) => n.message)).toEqual(["Could not delete AAA alert: Not found"]);
    expect(r.send).toHaveBeenCalledTimes(1);
  });

  it("tells the shell when a route flush landed, so it can reload the new page", async () => {
    const s = createDeleteStore();
    const seen: string[] = [];
    s.onSettled((why) => seen.push(why));
    s.schedule(req());
    s.flush("route");
    await vi.advanceTimersByTimeAsync(0);
    expect(seen).toEqual(["route"]);
  });

  it("notifies subscribers and keeps a stable view between changes", () => {
    const s = createDeleteStore();
    const seen = vi.fn();
    s.subscribe(seen);
    const v0 = s.getView();
    expect(s.getView()).toBe(v0);
    s.schedule(req());
    expect(seen).toHaveBeenCalled();
    expect(s.getView()).not.toBe(v0);
  });
});

describe("withoutHidden", () => {
  it("filters on the hidden ids and keeps the array when none are hidden", () => {
    const rows = [{ id: 1 }, { id: 2 }, { id: 3 }];
    expect(withoutHidden(rows, new Set([2]))).toEqual([{ id: 1 }, { id: 3 }]);
    expect(withoutHidden(rows, new Set())).toBe(rows);
  });
});
