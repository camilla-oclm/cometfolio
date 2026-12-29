import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { PlaybookRow } from "../api/client";
import { fmtNum } from "../format";
import { fmtDay } from "./CallRegistry";
import { AdviserNote, eventText, isNamed, levelText, reviewedText, stanceTone, suggestionText, viewText } from "./PlaybookPanel";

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

  it("starts the view with what it says, not with the name the row has already", () => {
    const view = (stance_text: string, ticker = "KO") => viewText({ ticker, stance_text });
    expect(view("1. KO (Coca-Cola) — buy ~$100 after the 2026-10-28 print")).toBe(`Buy ~$100 after the ${fmtDay("2026-10-28")} print`);
    expect(view("KO (Coca-Cola Co. (The)): hold")).toBe("Hold");
    expect(view("KO — trim to 5%")).toBe("Trim to 5%");
    expect(view("12% of the book · add on weakness")).toBe("12% of the book · add on weakness"); // a table's cells
    expect(view("Keep KO as it is")).toBe("Keep KO as it is");
  });

  it("says what an open suggestion waits for until that day is past", () => {
    const row = { open_call_action: "buy", act_by: "2026-11-12", waits_for: "2026-10-28", act_from: "2026-10-29" };
    expect(suggestionText(row, "2026-10-28")).toBe(`buy · waits for ${fmtDay("2026-10-28")}`);
    expect(suggestionText(row, "2026-10-29")).toBe(`buy · by ${fmtDay("2026-11-12")}`);
    expect(suggestionText({ ...row, act_by: null, waits_for: null, act_from: null })).toBe("buy");
  });
});

describe("the adviser's view in a holding's open row (2026-12-29)", () => {
  const row: PlaybookRow = {
    ticker: "KO", name: "Coca-Cola", weight_pct: 5, stance: "add",
    stance_text: "2. KO (Coca-Cola) — buy ~$100 after the 2099-10-28 print, only if volumes grow 3%",
    stance_report_id: 7, stance_at: "2026-09-06T08:00:00", level_kind: "invalidation", level: 55, zone_high: null,
    next_event: "earnings", next_event_date: "2099-10-28", last_review_kind: "moves", last_review_at: "2026-09-06T08:00:00",
    open_call_id: 3, open_call_action: "buy", act_by: "2099-11-12", waits_for: "2099-10-28", act_from: "2099-10-29",
  };
  const html = (over: Partial<PlaybookRow> = {}) =>
    renderToStaticMarkup(<MemoryRouter><AdviserNote row={{ ...row, ...over }} /></MemoryRouter>);

  it("is there for a share the adviser names or has a suggestion open on, and no other", () => {
    expect(isNamed(row)).toBe(true);
    expect(isNamed({ stance: null, stance_text: "", open_call_id: 3 })).toBe(true);
    expect(isNamed({ stance: null, stance_text: "", open_call_id: null })).toBe(false);
  });

  it("says the view, what is open, the price that changes it, and leads to the report", () => {
    const text = html();
    expect(text).toContain(`Buy ~$100 after the ${fmtDay("2099-10-28")} print, only if volumes grow 3%`);
    expect(text).toContain(`open suggestion: buy · waits for ${fmtDay("2099-10-28")} · give up below 55`);
    expect(text).toContain('href="/advisor?report=7"');
    expect(text).not.toContain("earnings"); // already among the row's facts
    expect(html({ next_event: "Investor day" })).toContain("Investor day");
  });

  it("leads to the list when only a suggestion is open", () => {
    const text = html({ stance: null, stance_text: "", stance_report_id: null, stance_at: null });
    expect(text).toContain("open suggestion: buy");
    expect(text).toContain('href="/advisor"');
  });
});
