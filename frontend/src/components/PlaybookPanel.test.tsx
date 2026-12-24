import { describe, expect, it } from "vitest";

import { fmtNum } from "../format";
import { eventText, levelText, reviewedText, stanceTone } from "./PlaybookPanel";

describe("playbook helpers (WP6)", () => {
  it("words the level, the event and the last review", () => {
    expect(levelText({ level_kind: "anchor", level: 91.60, zone_high: null })).toBe(`suggested at ${fmtNum(91.60)}`);
    expect(levelText({ level_kind: "invalidation", level: 505.5, zone_high: null })).toBe(`give up below ${fmtNum(505.5)}`);
    expect(levelText({ level_kind: "zone", level: 520, zone_high: 545 })).toBe(`buy at ${fmtNum(520)}–${fmtNum(545)}`);
    expect(levelText({ level_kind: null, level: null, zone_high: null })).toBe("—");
    expect(eventText({ next_event: "earnings", next_event_date: "2026-10-29" })).toMatch(/^earnings (29 Oct|Oct 29)$/);
    expect(eventText({ next_event: "Q1 print", next_event_date: null })).toBe("Q1 print");
    expect(eventText({ next_event: null, next_event_date: null })).toBe("—");
    expect(reviewedText({ last_review_kind: "moves", last_review_at: "2026-09-06T00:14:03" })).toMatch(/^Moves · (\d+ Sep|Sep \d+)$/);
    expect(reviewedText({ last_review_kind: null, last_review_at: null })).toBe("no report yet");
    expect(stanceTone("add")).toBe("bullish");
    expect(stanceTone("exit")).toBe("bearish");
    expect(stanceTone("hold")).toBe("");
  });
});
