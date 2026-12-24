import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { AlertSwitches } from "./AlertsPanel";

const noop = () => {};

describe("AlertSwitches (the two alert switches, in the phone Options fold and the desktop row)", () => {
  it("a day-move alert has both switches, with their on/off state", () => {
    const html = renderToStaticMarkup(
      <AlertSwitches alert={{ rule: "DAY_GAIN", repeat: true, session_only: false }} onChange={noop} />,
    );
    expect(html).toContain("Repeat");
    expect(html).toContain("Market hours only");
    expect(html).toMatch(/aria-pressed="true"[^>]*>Repeat/);
    expect(html).toMatch(/aria-pressed="false"[^>]*>Market hours only/);
  });

  it("a price alert has only the regular-session switch", () => {
    const html = renderToStaticMarkup(
      <AlertSwitches alert={{ rule: "PRICE_ABOVE", repeat: false, session_only: true }} onChange={noop} />,
    );
    expect(html).not.toContain("Repeat");
    expect(html).toContain("Market hours only");
  });
});
