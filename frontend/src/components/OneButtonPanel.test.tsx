import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";

import { OrchestratorStatus, OrchestratorStep } from "../api/client";
import { StepChips } from "./OneButtonPanel";

it("lets a long skip reason wrap instead of widening the page", () => {
  const reason = "Last scan was 21.0h ago — one scan per week in the chain; run it by hand to scan sooner";
  const step: OrchestratorStep = {
    key: "discovery", label: "Discovery scan", status: "skipped", detail: reason, error: null,
  };
  const html = renderToStaticMarkup(<StepChips steps={[step]} run={{} as OrchestratorStatus} />);
  expect(html).toContain(reason);
  expect(html).not.toContain("nowrap");
  expect(html).toContain("max-width:100%");
});
