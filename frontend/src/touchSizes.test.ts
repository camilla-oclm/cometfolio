import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

/* On a touch screen (pointer: coarse) the app's text inputs and dropdowns are
 * 40 px tall, like its buttons (2026-11-17). Read straight from the CSS. */
const css = readFileSync(new URL("./styles.css", import.meta.url), "utf8");

function coarseBlock(): string {
  const start = css.indexOf("@media (pointer: coarse) {\n  button,");
  expect(start).toBeGreaterThanOrEqual(0);
  return css.slice(start, css.indexOf("\n}\n", start));
}

describe("touch sizes", () => {
  it("text inputs and selects get a 40px minimum height on coarse pointers", () => {
    const m = /(input:not\([^)]*\),\s*select)\s*\{\s*min-height:\s*(\d+)px/.exec(coarseBlock());
    expect(m, "no input/select rule in the coarse block").not.toBeNull();
    expect(Number(m![2])).toBe(40);
    expect(m![1]).toContain("select");
  });

  it("the mouse layout keeps its own sizes (no min-height on inputs outside the coarse block)", () => {
    const outside = css.replace(coarseBlock(), "");
    expect(/\ninput,\s*select,\s*textarea\s*\{[^}]*min-height/.test(outside)).toBe(false);
  });

  it("the notifications button is its own block on a phone, under the form hint", () => {
    expect(css).toMatch(/@media \(max-width: 800px\) \{\s*\.notif-ask \{\s*display: block;/);
  });

  it("the alert switches sit in an Options fold inside the phone-only actions row, beside the other actions on desktop", () => {
    const src = readFileSync(new URL("./components/AlertsPanel.tsx", import.meta.url), "utf8");
    expect(src).toMatch(/<details className="alert-more"/);
    expect(src).toMatch(/\{!phone && hasOptions\(r\) && optionButtons\(r\)\}/);
  });

  it("each row of the Columns list is a 40px tap target on coarse pointers", () => {
    const comfort = readFileSync(new URL("./comfort.css", import.meta.url), "utf8");
    expect(comfort).toMatch(
      /@media \(pointer: coarse\) \{\s*\.col-chooser-pop label \{\s*min-height: 40px;/,
    );
  });

  it("columns the desktop choice hides are hidden above 800 px only (hide-lg)", () => {
    expect(css).toMatch(/@media \(min-width: 801px\) \{\s*\.hide-lg \{\s*display: none;/);
  });
});
