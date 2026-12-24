import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import MarkdownLite from "./MarkdownLite";

const html = (md: string): string => renderToStaticMarkup(<MarkdownLite text={md} />);

describe("MarkdownLite", () => {
  it("renders **bold** and *italic*", () => {
    const out = html("a **b** and *c*");
    expect(out).toContain("<strong>b</strong>");
    expect(out).toContain("<em>c</em>");
  });

  it("renders ***bold-italic*** with no stray asterisks", () => {
    const out = html("***xyz*** rest");
    expect(out).toContain("<strong><em>xyz</em></strong>");
    expect(out).not.toContain("*");
  });

  it("renders --- as a horizontal rule, not literal text", () => {
    const out = html("above\n\n---\n\nbelow");
    expect(out).toContain("<hr");
    expect(out).not.toContain("---");
  });

  it("renders a pipe table", () => {
    const out = html("| A | B |\n| --- | --- |\n| 1 | 2 |");
    expect(out).toContain("<table>");
    expect(out).toContain("<th>A</th>");
    expect(out).toContain("<td>1</td>");
  });

  it("does not treat a bare --- after a stray pipe as a table separator", () => {
    const out = html("note: a | b\n\n---\n\ntail");
    expect(out).toContain("<hr");
    expect(out).not.toContain("<table>");
  });

  it("soft-wraps consecutive lines into one paragraph by default", () => {
    const out = html("CAT — trim\nINTU — buy");
    expect(out).toContain("<p>CAT — trim INTU — buy</p>");
  });

  it("breakLines renders each line as its own paragraph (bottom-line contract)", () => {
    const out = renderToStaticMarkup(
      <MarkdownLite text={"CAT — trim into res 960.00\nINTU — buy toward sup 85.40"} breakLines />
    );
    expect(out).toContain("<p>CAT — trim into res 960.00</p>");
    expect(out).toContain("<p>INTU — buy toward sup 85.40</p>");
  });
});
