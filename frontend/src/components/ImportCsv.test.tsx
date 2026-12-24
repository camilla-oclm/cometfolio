import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import ImportCsv from "./ImportCsv";

// What a folding panel holds is checked here open; the folding has its own test.
vi.mock("./PhoneFold", () => ({
  default: (p: { title: unknown; children: unknown }) => (
    <section>
      <h3>{p.title as string}</h3>
      {p.children as string}
    </section>
  ),
}));

describe("ImportCsv help text", () => {
  it("says cash rows are imported as deposits and withdrawals, not skipped", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <ImportCsv />
      </MemoryRouter>,
    );
    expect(html).toContain("deposits");
    expect(html).toContain("withdrawals");
    expect(html).not.toContain("Cash rows are skipped");
  });
});
