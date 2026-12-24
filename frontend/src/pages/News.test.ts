import { describe, expect, it } from "vitest";
import { articleLimit } from "./News";

describe("articleLimit", () => {
  it("asks for whole fetches that cover what the list shows", () => {
    expect(articleLimit(8)).toBe(40); // the first page of eight
    expect(articleLimit(40)).toBe(40);
    expect(articleLimit(48)).toBe(80); // "Show more" past the loaded forty
    expect(articleLimit(0)).toBe(40);
  });
});
