import { describe, expect, it } from "vitest";

import { fadesRight } from "./tableFade";

describe("fadesRight: a table that scrolls sideways fades its right edge", () => {
  it("fades while there is more to the right", () => {
    expect(fadesRight(0, 1400, 900)).toBe(true);
    expect(fadesRight(300, 1400, 900)).toBe(true);
  });

  it("does not fade a table that fits", () => {
    expect(fadesRight(0, 900, 900)).toBe(false);
    expect(fadesRight(0, 901, 900)).toBe(false); // a rounding pixel is not a scroll
  });

  it("stops fading once scrolled to the end", () => {
    expect(fadesRight(500, 1400, 900)).toBe(false);
    expect(fadesRight(499.5, 1400, 900)).toBe(false);
  });
});
