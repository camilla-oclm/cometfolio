import { readdirSync, readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

/* No emoji in the interface (2026-12-24): they bring their own colours, look
 * different on every system and shout over the figures. Words, or the line
 * icons of components/Icons.tsx, say the same. */
const EMOJI =
  /[\u{1F300}-\u{1FAFF}\u{2600}-\u{2712}\u{2715}-\u{27BF}\u{2B00}-\u{2BFF}\u{231A}-\u{23FF}\u{FE0F}\u{24D8}]/u;

const root = new URL("./", import.meta.url);

describe("the interface", () => {
  it("has no emoji in any source file", () => {
    const files = readdirSync(root, { recursive: true, encoding: "utf8" }).filter(
      (f) => /\.(tsx?|css)$/.test(f) && !/\.test\.tsx?$/.test(f),
    );
    expect(files.length).toBeGreaterThan(50);
    const found = files.flatMap((f) =>
      readFileSync(new URL(f, root), "utf8")
        .split("\n")
        .flatMap((line, i) => (EMOJI.test(line) ? [`${f}:${i + 1} ${line.trim().slice(0, 60)}`] : [])),
    );
    expect(found).toEqual([]);
  });
});
