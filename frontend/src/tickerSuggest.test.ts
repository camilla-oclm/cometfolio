import { describe, expect, it, vi } from "vitest";

import {
  createLatest,
  resolveTicker,
  resolveTyped,
  typeWord,
  mergeSuggestions,
  moveActive,
  shouldSearch,
  suggestionDetail,
} from "./tickerSuggest";
import { researchPath, shouldOpenSearch } from "./globalSearch";

const known = { holdings: ["AAA", "ACME.DE"], watchlist: ["BBB", "AAA"] };
const m = (symbol: string, name = "", exchange = "", type = "EQUITY") => ({
  symbol,
  name,
  exchange,
  type,
});

describe("mergeSuggestions", () => {
  it("offers a Yahoo match for a company name, which the symbol never contains", () => {
    const out = mergeSuggestions("Acme", { holdings: [], watchlist: [] }, [
      m("ACME.DE", "Acme Corp", "XETRA"),
    ]);
    expect(out).toEqual([
      { symbol: "ACME.DE", name: "Acme Corp", exchange: "XETRA", type: "EQUITY", known: null },
    ]);
  });

  it("puts holdings, then watchlist names, before Yahoo's other matches", () => {
    const out = mergeSuggestions("a", known, [m("ZZZ", "Zed"), m("BBB", "Beta Inc"), m("AAA", "Alpha")]);
    expect(out.map((s) => [s.symbol, s.known])).toEqual([
      ["AAA", "holding"],
      ["ACME.DE", "holding"],
      ["BBB", "watchlist"],
      ["ZZZ", null],
    ]);
  });

  it("merges duplicates by symbol and fills the known row from Yahoo", () => {
    const out = mergeSuggestions("aaa", known, [m("aaa", "Alpha Inc", "NYSE")]);
    expect(out).toHaveLength(1);
    expect(out[0]).toMatchObject({ symbol: "AAA", name: "Alpha Inc", exchange: "NYSE", known: "holding" });
  });

  it("a known name that does not match the query stays out, unless Yahoo found it", () => {
    expect(mergeSuggestions("bbb", known, []).map((s) => s.symbol)).toEqual(["BBB"]);
    expect(mergeSuggestions("acme", known, [m("ACME.DE", "Acme")]).map((s) => s.symbol)).toEqual(["ACME.DE"]);
  });

  it("with Yahoo down the known tickers are still offered; an empty query lists them all", () => {
    expect(mergeSuggestions("bb", known, []).map((s) => s.symbol)).toEqual(["BBB"]);
    expect(mergeSuggestions("", known, []).map((s) => s.symbol)).toEqual(["AAA", "ACME.DE", "BBB"]);
  });

  it("drops rows without a symbol and caps the list", () => {
    const many = Array.from({ length: 30 }, (_, i) => m(`S${i}`));
    expect(mergeSuggestions("s", { holdings: [], watchlist: [] }, [m(""), ...many], 8)).toHaveLength(8);
    expect(mergeSuggestions("s", { holdings: [], watchlist: [] }, [m("")])).toEqual([]);
  });

  it("describes a row", () => {
    expect(suggestionDetail({ ...m("X", "Xco", "NYSE", "ETF"), known: null })).toBe("Xco · NYSE · ETF");
    expect(suggestionDetail({ ...m("X", "", "", ""), known: null })).toBe("");
  });
});

describe("shouldSearch", () => {
  it("needs two characters after trimming", () => {
    expect(shouldSearch("")).toBe(false);
    expect(shouldSearch(" a ")).toBe(false);
    expect(shouldSearch("ac")).toBe(true);
  });
});

describe("createLatest", () => {
  it("lets only the newest answer land", () => {
    const l = createLatest();
    const first = l.next();
    const second = l.next();
    expect(l.isCurrent(first)).toBe(false);
    expect(l.isCurrent(second)).toBe(true);
    l.cancel();
    expect(l.isCurrent(second)).toBe(false);
  });
});

describe("moveActive", () => {
  it("steps and wraps; nothing to highlight in an empty list", () => {
    expect(moveActive(-1, "ArrowDown", 3)).toBe(0);
    expect(moveActive(2, "ArrowDown", 3)).toBe(0);
    expect(moveActive(-1, "ArrowUp", 3)).toBe(2);
    expect(moveActive(0, "ArrowUp", 3)).toBe(2);
    expect(moveActive(1, "ArrowUp", 3)).toBe(0);
    expect(moveActive(0, "ArrowDown", 0)).toBe(-1);
  });
});

describe("shouldOpenSearch (F5)", () => {
  it("opens on a bare slash outside any field", () => {
    expect(shouldOpenSearch({ key: "/", target: { tagName: "BODY" } })).toBe(true);
    expect(shouldOpenSearch({ key: "/", target: { tagName: "DIV" } })).toBe(true);
    expect(shouldOpenSearch({ key: "/", target: null })).toBe(true);
  });
  it("stays out of the way while typing", () => {
    for (const tagName of ["INPUT", "textarea", "SELECT"]) {
      expect(shouldOpenSearch({ key: "/", target: { tagName } })).toBe(false);
    }
    expect(shouldOpenSearch({ key: "/", target: { tagName: "DIV", isContentEditable: true } })).toBe(false);
  });
  it("ignores modifier keys, other keys and handled events", () => {
    expect(shouldOpenSearch({ key: "/", ctrlKey: true })).toBe(false);
    expect(shouldOpenSearch({ key: "/", metaKey: true })).toBe(false);
    expect(shouldOpenSearch({ key: "/", altKey: true })).toBe(false);
    expect(shouldOpenSearch({ key: "a" })).toBe(false);
    expect(shouldOpenSearch({ key: "/", defaultPrevented: true })).toBe(false);
  });
});

describe("researchPath", () => {
  it("builds the link the app uses elsewhere", () => {
    expect(researchPath(" acme.de ")).toBe("/research?ticker=ACME.DE");
    expect(researchPath("BTC-USD")).toBe("/research?ticker=BTC-USD");
  });
});

describe("resolveTyped (Enter in a search field)", () => {
  const k = { holdings: ["AAA"], watchlist: ["acme.de"] };
  it("a known ticker typed in full is kept, in any case", () => {
    expect(resolveTyped("aaa", k, [m("AAAX", "Other")])).toBe("AAA");
    expect(resolveTyped("ACME.DE", k, [])).toBe("ACME.DE");
  });
  it("an exact symbol among the matches beats the first match", () => {
    expect(resolveTyped("bbb", { holdings: [], watchlist: [] }, [m("BBBX", "x"), m("BBB", "y")])).toBe("BBB");
  });
  it("a company name takes the first match", () => {
    expect(resolveTyped("Acme", { holdings: [], watchlist: [] }, [m("ACMD.DE", "Acme Corp"), m("ACMX")])).toBe("ACMD.DE");
  });
  it("no matches keeps the text, upper-cased and trimmed", () => {
    expect(resolveTyped("  zzz9 ", { holdings: [], watchlist: [] }, [])).toBe("ZZZ9");
    expect(resolveTyped("   ", k, [])).toBe("");
  });
});

describe("resolveTicker (asks on the spot)", () => {
  const none = { holdings: [], watchlist: [] };
  it("asks the search for a company name and takes its first match", async () => {
    const search = vi.fn().mockResolvedValue([m("ACME.DE", "Acme Corp")]);
    expect(await resolveTicker("Acme", { known: async () => none, search })).toBe("ACME.DE");
    expect(search).toHaveBeenCalledWith("Acme");
  });
  it("a failed search or known list falls back to the typed text", async () => {
    const deps = { known: () => Promise.reject(new Error("x")), search: () => Promise.reject(new Error("y")) };
    expect(await resolveTicker("acme", deps)).toBe("ACME");
  });
  it("a one-character text makes no search", async () => {
    const search = vi.fn();
    expect(await resolveTicker("a", { known: async () => none, search })).toBe("A");
    expect(search).not.toHaveBeenCalled();
  });
  it("a ticker of your own typed in full goes at once, without a search", async () => {
    const search = vi.fn();
    expect(await resolveTicker("acme.de", { known: async () => known, search })).toBe("ACME.DE");
    expect(search).not.toHaveBeenCalled();
  });
  it("a search that takes too long falls back to the typed text", async () => {
    vi.useFakeTimers();
    try {
      const never = () => new Promise<never>(() => {});
      const answer = resolveTicker("Acme", { known: async () => none, search: never }, 2500);
      await vi.advanceTimersByTimeAsync(2500);
      expect(await answer).toBe("ACME");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("typeWord", () => {
  it("uses plain words, and sentence case for an unknown type", () => {
    expect(["EQUITY", "ETF", "MUTUALFUND", "INDEX", "CRYPTOCURRENCY", "CURRENCY", "FUTURE"].map(typeWord)).toEqual([
      "Share", "ETF", "Fund", "Index", "Crypto", "Currency", "Future",
    ]);
    expect(typeWord("etf")).toBe("ETF");
    expect(typeWord("MONEYMARKET")).toBe("Moneymarket");
    expect(typeWord("")).toBe("");
  });
  it("shows in the suggestion line", () => {
    expect(suggestionDetail({ ...m("X", "Xco", "NYSE", "EQUITY"), known: null })).toBe("Xco · NYSE · Share");
  });
});
