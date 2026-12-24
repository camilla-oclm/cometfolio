import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DailyBriefResponse } from "../api/client";
import DailyBriefCard from "./DailyBriefCard";
import { fmtDay } from "./CallRegistry";

// Friday's brief, viewed later: stale by date on every following day.
const fridays: DailyBriefResponse = {
  brief: {
    id: 1,
    date: "2026-09-04",
    created_at: "2026-09-04T07:05:00",
    model: "test-model",
    content: "Tape was quiet.",
  },
  dates: ["2026-09-04"],
  llm_enabled: true,
  llm_ready: true,
};

const html = (): string =>
  renderToStaticMarkup(<DailyBriefCard data={fridays} error={null} onReload={() => {}} />);

describe("DailyBriefCard stale note", () => {
  afterEach(() => vi.useRealTimers());

  it("says the markets are closed on a weekend, without the rewrite nudge", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 8, 5, 10)); // Saturday, local
    const out = html();
    expect(out).toContain(`Markets are closed — the latest brief is from ${fmtDay("2026-09-04")}.`);
    expect(out).not.toContain("write a fresh");
    // The button stays — a weekend rewrite is still allowed, just not nagged.
    expect(out).toContain("Write today");
  });

  it("nudges for a fresh brief on a weekday", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2026, 8, 7, 10)); // Monday, local
    const out = html();
    expect(out).toContain("write a fresh");
    expect(out).not.toContain("Markets are closed");
  });
});
