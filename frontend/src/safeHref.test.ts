import { describe, expect, it } from "vitest";
import { safeHref } from "./safeHref";

describe("safeHref", () => {
  it("keeps web addresses", () => {
    expect(safeHref("https://example.com/a?b=1")).toBe("https://example.com/a?b=1");
    expect(safeHref("HTTP://example.com")).toBe("HTTP://example.com");
  });
  it("drops everything that is not one", () => {
    for (const bad of ["javascript:alert(1)", " javascript:alert(1)", "data:text/html,x", "//example.com", "httpx://a", "", null, undefined])
      expect(safeHref(bad)).toBeUndefined();
  });
});
