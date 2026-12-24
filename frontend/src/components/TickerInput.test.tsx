import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import TickerInput from "./TickerInput";

describe("TickerInput", () => {
  it("renders a closed combobox with a hidden listbox and keeps the typed text", () => {
    const html = renderToStaticMarkup(
      <TickerInput value="acme" onChange={() => {}} required placeholder="e.g. AAPL" />,
    );
    expect(html).toContain('role="combobox"');
    expect(html).toContain('aria-expanded="false"');
    expect(html).toContain('aria-autocomplete="list"');
    expect(html).toContain('role="listbox"');
    expect(html).toContain("hidden");
    expect(html).toContain('value="acme"');
    expect(html).toContain("required");
  });
});
