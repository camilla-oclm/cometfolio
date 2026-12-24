import { expect, it } from "vitest";
import { readFold, saveFold } from "./foldMemory";

function store(first?: string) {
  const all = new Map<string, string>(first === undefined ? [] : [["portfolio.folds", first]]);
  return {
    getItem: (k: string) => all.get(k) ?? null,
    setItem: (k: string, v: string) => void all.set(k, v),
  };
}

it("remembers each panel by itself, and knows one never touched", () => {
  const s = store();
  saveFold(s, "a", true);
  saveFold(s, "b", false);
  expect([readFold(s, "a"), readFold(s, "b"), readFold(s, "c")]).toEqual([true, false, null]);
});

it("reads nothing out of a blocked or broken storage", () => {
  const blocked = {
    getItem: () => {
      throw new Error("denied");
    },
    setItem: () => {
      throw new Error("denied");
    },
  };
  expect(readFold(null, "a")).toBeNull();
  expect(readFold(blocked, "a")).toBeNull();
  expect(() => saveFold(blocked, "a", true)).not.toThrow();
  for (const junk of ["{", "null", "[1]", '{"a":"yes"}']) expect(readFold(store(junk), "a")).toBeNull();
});
