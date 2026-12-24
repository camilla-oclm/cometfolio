import { describe, expect, it } from "vitest";

import {
  ColumnDef,
  StorageLike,
  defaultVisible,
  loadChoice,
  mergeChoice,
  resetChoice,
  saveChoice,
  serializeChoice,
  toggleColumn,
} from "./columnChoice";
import {
  NO_SECTOR,
  NO_THEME,
  groupHoldings,
  loadGroupMode,
  parseGroupMode,
  saveGroupMode,
  subtotalOf,
} from "./holdingGroups";

const cols: ColumnDef[] = [
  { key: "ticker", label: "Ticker", locked: true },
  { key: "name", label: "Name" },
  { key: "w1", label: "1W" },
  { key: "m1", label: "1M", defaultOn: false },
];

function memory(initial: Record<string, string> = {}): StorageLike & { data: Record<string, string> } {
  const data = { ...initial };
  return {
    data,
    getItem: (k) => (k in data ? data[k] : null),
    setItem: (k, v) => void (data[k] = v),
    removeItem: (k) => void delete data[k],
  };
}

const blocked: StorageLike = {
  getItem() {
    throw new Error("blocked");
  },
  setItem() {
    throw new Error("blocked");
  },
  removeItem() {
    throw new Error("blocked");
  },
};

describe("column choice", () => {
  it("starts from the defaults", () => {
    expect([...defaultVisible(cols)]).toEqual(["ticker", "name", "w1"]);
    expect([...loadChoice(cols, "k", memory())]).toEqual(["ticker", "name", "w1"]);
  });

  it("keeps what was saved and round-trips", () => {
    const store = memory();
    const next = toggleColumn(cols, toggleColumn(cols, defaultVisible(cols), "name"), "m1");
    expect(saveChoice(cols, "k", store, next)).toBe(true);
    expect([...loadChoice(cols, "k", store)].sort()).toEqual(["m1", "ticker", "w1"]);
  });

  it("ignores unknown or retired keys in a saved choice", () => {
    const saved = { on: ["ticker", "gone", 7], off: ["name", "alsoGone"] };
    expect([...mergeChoice(cols, saved)].sort()).toEqual(["ticker", "w1"]);
  });

  it("a column added later takes its default, not the old choice", () => {
    const saved = JSON.stringify({ on: ["ticker"], off: ["name"] }); // saved before w1 and m1 existed
    const out = loadChoice(cols, "k", memory({ k: saved }));
    expect([...out].sort()).toEqual(["ticker", "w1"]); // w1 default on, m1 default off
  });

  it("the ticker cannot be hidden, even by a saved choice", () => {
    expect(toggleColumn(cols, defaultVisible(cols), "ticker").has("ticker")).toBe(true);
    expect(mergeChoice(cols, { on: [], off: ["ticker"] }).has("ticker")).toBe(true);
  });

  it("reset forgets the choice", () => {
    const store = memory();
    saveChoice(cols, "k", store, new Set(["ticker"]));
    resetChoice("k", store);
    expect([...loadChoice(cols, "k", store)]).toEqual(["ticker", "name", "w1"]);
  });

  it("works when storage is blocked, missing or damaged", () => {
    expect([...loadChoice(cols, "k", blocked)]).toEqual(["ticker", "name", "w1"]);
    expect([...loadChoice(cols, "k", null)]).toEqual(["ticker", "name", "w1"]);
    expect(saveChoice(cols, "k", blocked, new Set(["ticker"]))).toBe(false);
    expect(saveChoice(cols, "k", null, new Set(["ticker"]))).toBe(false);
    expect(() => resetChoice("k", blocked)).not.toThrow();
    expect([...loadChoice(cols, "k", memory({ k: "{not json" }))]).toEqual(["ticker", "name", "w1"]);
    expect(serializeChoice(cols, new Set(["ticker"]))).toContain('"off":["name","w1","m1"]');
  });
});

const h = (
  ticker: string,
  sector: string,
  currency: string,
  value: number | null,
  cost: number | null,
  weight: number | null,
) => ({
  ticker,
  sector,
  currency,
  market_value: value,
  cost_basis_base: cost,
  unrealized_pnl: value != null && cost != null ? value - cost : null,
  weight_pct: weight,
});

const rows = [
  h("AAA", "Technology", "USD", 500, 400, 50),
  h("BBB", "Utilities", "EUR", 300, 330, 30),
  h("CCC", "Technology", "USD", 150, 100, 15),
  h("DDD", "", "GBP", 50, 50, 5),
];
const theme = (t: string) => ({ AAA: "Big", CCC: "Big", BBB: "Small" })[t];

describe("holding groups", () => {
  it("sums value, weight and pnl, with the percentage on the group's cost", () => {
    const s = subtotalOf(rows.filter((r) => r.sector === "Technology"));
    expect(s).toEqual({ value: 650, weight: 65, pnl: 150, pnlPct: 30 });
  });

  it("groups by theme, largest value first, the no-theme group last", () => {
    const g = groupHoldings(rows, "theme", theme);
    expect(g.map((x) => [x.label, x.rows.map((r) => r.ticker)])).toEqual([
      ["Big", ["AAA", "CCC"]],
      ["Small", ["BBB"]],
      [NO_THEME, ["DDD"]],
    ]);
  });

  it("the no-sector group is last even when it is the biggest", () => {
    const big = [h("XXX", "", "USD", 9000, 1, 90), ...rows];
    const g = groupHoldings(big, "sector", theme);
    expect(g[g.length - 1].label).toBe(NO_SECTOR);
    expect(g.map((x) => x.label)).toEqual(["Technology", "Utilities", NO_SECTOR]);
  });

  it("groups by currency and keeps the incoming order inside a group", () => {
    const reversed = [...rows].reverse();
    const g = groupHoldings(reversed, "currency", theme);
    expect(g.map((x) => x.label)).toEqual(["USD", "EUR", "GBP"]);
    expect(g[0].rows.map((r) => r.ticker)).toEqual(["CCC", "AAA"]);
  });

  it("an unpriced name adds no value and no pnl", () => {
    const s = subtotalOf([h("AAA", "T", "USD", 100, 80, 10), h("ZZZ", "T", "USD", null, 50, null)]);
    expect(s).toEqual({ value: 100, weight: 10, pnl: 20, pnlPct: 25 });
    expect(subtotalOf([h("ZZZ", "T", "USD", null, null, null)]).pnlPct).toBeNull();
  });

  it("remembers the grouping, and falls back to none", () => {
    const store = memory();
    saveGroupMode(store, "sector");
    expect(loadGroupMode(store)).toBe("sector");
    saveGroupMode(store, "none");
    expect(loadGroupMode(store)).toBe("none");
    expect(parseGroupMode("rubbish")).toBe("none");
    expect(loadGroupMode(blocked)).toBe("none");
    expect(() => saveGroupMode(blocked, "theme")).not.toThrow();
  });
});
