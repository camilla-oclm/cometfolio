import { describe, expect, it } from "vitest";

import {
  PAGE_SIZE,
  TxFilter,
  countLine,
  filterTransactions,
  isFiltered,
  pageRows,
  parseTxFilter,
  txYears,
  writeTxFilter,
} from "./txFilter";

const rows = [
  { id: 1, ticker: "AAPL", type: "BUY", date: "2024-03-12" },
  { id: 2, ticker: "AAPL", type: "SELL", date: "2025-06-02" },
  { id: 3, ticker: "KO", type: "DIVIDEND", date: "2025-04-01" },
  { id: 4, ticker: "MSFT", type: "BUY", date: "2026-01-20" },
  { id: 5, ticker: "VUSA.L", type: "BUY", date: "2026-07-03" },
];
const none: TxFilter = { ticker: "", type: "", year: "" };

describe("filterTransactions", () => {
  it("keeps everything when no filter is set", () => {
    expect(filterTransactions(rows, none)).toHaveLength(5);
    expect(isFiltered(none)).toBe(false);
  });

  it("filters by ticker (any case, from the start of the symbol)", () => {
    expect(filterTransactions(rows, { ...none, ticker: "aapl" }).map((r) => r.id)).toEqual([1, 2]);
    expect(filterTransactions(rows, { ...none, ticker: "VUSA" }).map((r) => r.id)).toEqual([5]);
    expect(filterTransactions(rows, { ...none, ticker: "  ko " }).map((r) => r.id)).toEqual([3]);
  });

  it("filters by type and by year", () => {
    expect(filterTransactions(rows, { ...none, type: "BUY" }).map((r) => r.id)).toEqual([1, 4, 5]);
    expect(filterTransactions(rows, { ...none, year: "2025" }).map((r) => r.id)).toEqual([2, 3]);
  });

  it("combines the three", () => {
    expect(filterTransactions(rows, { ticker: "AAPL", type: "SELL", year: "2025" }).map((r) => r.id)).toEqual([2]);
    expect(filterTransactions(rows, { ticker: "AAPL", type: "SELL", year: "2024" })).toEqual([]);
  });
});

describe("the filter lives in the address", () => {
  it("round-trips through the query string, so a reload or a shared link keeps it", () => {
    const f: TxFilter = { ticker: "AAPL", type: "BUY", year: "2025" };
    const params = writeTxFilter(new URLSearchParams(), f);
    expect(parseTxFilter(new URLSearchParams(params.toString()))).toEqual(f);
  });

  it("leaves empty parts out of the address and other parameters alone", () => {
    const base = new URLSearchParams("x=1");
    const params = writeTxFilter(base, { ticker: "KO", type: "", year: "" });
    expect(params.get("x")).toBe("1");
    expect(params.get("tx_ticker")).toBe("KO");
    expect(params.has("tx_type")).toBe(false);
    expect(params.has("tx_year")).toBe(false);
    const cleared = writeTxFilter(params, none);
    expect(cleared.toString()).toBe("x=1");
  });

  it("ignores a type or a year it does not know", () => {
    const f = parseTxFilter(new URLSearchParams("tx_type=NOPE&tx_year=abc"));
    expect(f).toEqual(none);
  });
});

describe("txYears", () => {
  it("lists the years that occur, newest first", () => {
    expect(txYears(rows)).toEqual(["2026", "2025", "2024"]);
  });
});

describe("paging by 50", () => {
  const many = Array.from({ length: 120 }, (_, i) => ({ id: i }));

  it("shows the first 50, then 50 more at a time", () => {
    expect(PAGE_SIZE).toBe(50);
    expect(pageRows(many, 1)).toHaveLength(50);
    expect(pageRows(many, 2)).toHaveLength(100);
    expect(pageRows(many, 3)).toHaveLength(120);
    expect(pageRows(many, 9)).toHaveLength(120);
  });
});

describe("countLine", () => {
  it("says how many are shown of how many match, and of how many in all", () => {
    expect(countLine(40, 40, 40)).toBe("40 transactions");
    expect(countLine(1, 1, 1)).toBe("1 transaction");
    expect(countLine(50, 120, 120)).toBe("Showing 50 of 120 transactions");
    expect(countLine(50, 90, 120)).toBe("Showing 50 of 90 matching (120 in all)");
    expect(countLine(12, 12, 120)).toBe("12 matching (120 in all)");
    expect(countLine(0, 0, 120)).toBe("No transaction matches (120 in all)");
  });
});
