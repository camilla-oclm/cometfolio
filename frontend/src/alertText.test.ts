import { describe, expect, it } from "vitest";

import { alertConditionText, alertOptionWords, costTriggerText, triggerTone } from "./alertText";

describe("alert wording", () => {
  it("words the two from-my-cost rules", () => {
    expect(alertConditionText("COST_ABOVE", 20, "USD")).toBe("20% above my cost");
    expect(alertConditionText("COST_BELOW", 12.5, "USD")).toBe("12.5% below my cost");
  });

  it("keeps the wording of the older rules", () => {
    expect(alertConditionText("DAY_GAIN", 5, "USD")).toBe("day gain ≥ 5%");
    expect(alertConditionText("DAY_LOSS", 5, "USD")).toBe("day loss ≥ 5%");
  });

  it("tones a fired alert by its direction", () => {
    expect(triggerTone("PRICE_ABOVE")).toBe("bullish");
    expect(triggerTone("DAY_GAIN")).toBe("bullish");
    expect(triggerTone("COST_ABOVE")).toBe("bullish");
    expect(triggerTone("PRICE_BELOW")).toBe("bearish");
    expect(triggerTone("DAY_LOSS")).toBe("bearish");
    expect(triggerTone("COST_BELOW")).toBe("bearish");
  });

  it("lists the options that are on, in words", () => {
    expect(alertOptionWords({ repeat: false, session_only: false })).toEqual([]);
    expect(alertOptionWords({ repeat: true, session_only: false })).toEqual(["repeats"]);
    expect(alertOptionWords({ repeat: true, session_only: true })).toEqual([
      "repeats",
      "regular session",
    ]);
  });

  it("says what a held cost alert triggers at", () => {
    const text = costTriggerText({ held: true, avg_cost: 100, trigger_price: 120 }, "USD");
    expect(text).toContain("avg cost");
    expect(text).toContain("100.00");
    expect(text).toContain("120.00");
  });

  it("says a cost alert on a name no longer held cannot fire", () => {
    expect(costTriggerText({ held: false, avg_cost: null, trigger_price: null }, "USD")).toBe(
      "not held now, so it can't fire",
    );
  });

  it("says nothing for a rule that is not a cost rule", () => {
    expect(costTriggerText({ held: null, avg_cost: null, trigger_price: null }, "USD")).toBeNull();
  });
});
