import { describe, expect, it } from "vitest";

import {
  HOLDINGS_PHONE,
  WATCHLIST_PHONE,
  cleanChoice,
  columnClass,
  loadPhoneColumns,
  resetPhoneColumns,
  savePhoneColumns,
  togglePhoneColumn,
} from "./phoneColumns";
import { StorageLike } from "./columnChoice";

function memory(): StorageLike & { data: Record<string, string> } {
  const data: Record<string, string> = {};
  return {
    data,
    getItem: (k) => data[k] ?? null,
    setItem: (k, v) => {
      data[k] = v;
    },
    removeItem: (k) => {
      delete data[k];
    },
  };
}

describe("phone column choice", () => {
  it("defaults are today's phone columns, and all are allowed", () => {
    expect(HOLDINGS_PHONE.defaults).toEqual(["price", "day", "pnl"]);
    expect(WATCHLIST_PHONE.defaults).toEqual(["price", "target"]);
    for (const t of [HOLDINGS_PHONE, WATCHLIST_PHONE]) {
      expect(cleanChoice(t, t.defaults)).toEqual(t.defaults);
      expect(t.defaults.length).toBeLessThanOrEqual(t.max);
    }
  });

  it("nothing saved gives the defaults; the desktop key is not the phone key", () => {
    const s = memory();
    expect(loadPhoneColumns(HOLDINGS_PHONE, s)).toEqual(["price", "day", "pnl"]);
    expect(loadPhoneColumns(HOLDINGS_PHONE, null)).toEqual(["price", "day", "pnl"]);
    expect(HOLDINGS_PHONE.storageKey).not.toBe("portfolio.holdings.columns");
    expect(WATCHLIST_PHONE.storageKey).not.toBe("watchlist.columns");
  });

  it("a saved choice comes back, in table order", () => {
    const s = memory();
    expect(savePhoneColumns(HOLDINGS_PHONE, s, ["value", "price"])).toBe(true);
    expect(loadPhoneColumns(HOLDINGS_PHONE, s)).toEqual(["price", "value"]);
  });

  it("damaged, unknown or too many keys are cleaned; an empty result falls back to the defaults", () => {
    const s = memory();
    s.setItem(HOLDINGS_PHONE.storageKey, "{not json");
    expect(loadPhoneColumns(HOLDINGS_PHONE, s)).toEqual(["price", "day", "pnl"]);
    s.setItem(HOLDINGS_PHONE.storageKey, JSON.stringify(["name", "xirr", "qty"]));
    expect(loadPhoneColumns(HOLDINGS_PHONE, s)).toEqual(["price", "day", "pnl"]);
    s.setItem(HOLDINGS_PHONE.storageKey, JSON.stringify(["price", "day", "w1", "m1", "ytd", "value"]));
    expect(loadPhoneColumns(HOLDINGS_PHONE, s)).toEqual(["price", "day", "w1"]);
  });

  it("the Watchlist is capped at two (some sets of three clip at 390 px)", () => {
    expect(WATCHLIST_PHONE.max).toBe(2);
    expect(togglePhoneColumn(WATCHLIST_PHONE, ["price", "target"], "trend")).toEqual(["price", "target"]);
    expect(togglePhoneColumn(WATCHLIST_PHONE, ["price"], "trend")).toEqual(["price", "trend"]);
    expect(cleanChoice(WATCHLIST_PHONE, ["price", "trend", "rsi"])).toEqual(["price", "trend"]);
  });

  it("toggling: cap at three, the last one stays, unknown keys are ignored", () => {
    const t = HOLDINGS_PHONE;
    expect(togglePhoneColumn(t, ["price", "day", "pnl"], "value")).toEqual(["price", "day", "pnl"]);
    expect(togglePhoneColumn(t, ["price", "day", "pnl"], "day")).toEqual(["price", "pnl"]);
    expect(togglePhoneColumn(t, ["price", "pnl"], "value")).toEqual(["price", "value", "pnl"]);
    expect(togglePhoneColumn(t, ["price"], "price")).toEqual(["price"]);
    expect(togglePhoneColumn(t, ["price"], "name")).toEqual(["price"]);
  });

  it("blocked storage does not throw", () => {
    const bad: StorageLike = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
      removeItem: () => {
        throw new Error("blocked");
      },
    };
    expect(loadPhoneColumns(WATCHLIST_PHONE, bad)).toEqual(["price", "target"]);
    expect(savePhoneColumns(WATCHLIST_PHONE, bad, ["price"])).toBe(false);
    expect(() => resetPhoneColumns(WATCHLIST_PHONE, bad)).not.toThrow();
  });

  it("reset forgets the choice", () => {
    const s = memory();
    savePhoneColumns(WATCHLIST_PHONE, s, ["trend"]);
    resetPhoneColumns(WATCHLIST_PHONE, s);
    expect(loadPhoneColumns(WATCHLIST_PHONE, s)).toEqual(["price", "target"]);
  });

  it("a cell's classes: hidden above 800 px by the desktop choice, below by the phone choice", () => {
    expect(columnClass(true, true, "num")).toBe("num");
    expect(columnClass(true, false, "num")).toBe("num hide-sm");
    expect(columnClass(false, true)).toBe("hide-lg");
    expect(columnClass(false, false, "x")).toBe("x hide-lg hide-sm");
    expect(columnClass(true, true)).toBeUndefined();
  });
});
