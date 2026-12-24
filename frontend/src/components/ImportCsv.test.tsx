import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import ImportCsv from "./ImportCsv";

describe("ImportCsv help text", () => {
  it("says cash rows are imported as deposits and withdrawals, not skipped", () => {
    const html = renderToStaticMarkup(<ImportCsv onImported={() => {}} />);
    expect(html).toContain("deposits");
    expect(html).toContain("withdrawals");
    expect(html).not.toContain("Cash rows are skipped");
  });
});
