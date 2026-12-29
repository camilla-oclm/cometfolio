import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { MoodReport, MoodTally } from "./api/client";
import { moodTile, moodTone } from "./newsMood";
import { MoodPanel } from "./pages/News";

vi.mock("./components/Chart", () => ({ default: () => <div>chart</div> }));

const week = (good: number, neutral: number, bad: number, net: number, tone: MoodTally["tone"]): MoodTally => ({
  articles: good + neutral + bad, good, neutral, bad, net, tone,
});
const yours = week(20, 20, 10, 20, "fairly good");
const market = week(1, 2, 7, -60, "bad");

describe("the Dashboard's News mood tile", () => {
  it("says the week's word for your shares, and the market's beside it", () => {
    expect(moodTile(yours, market, true)).toEqual({ value: "Fairly good", sub: "this week · market: bad" });
    expect(moodTile(yours, null, true)).toEqual({ value: "Fairly good", sub: "this week" });
  });

  it("tells a quiet week from news never read", () => {
    expect(moodTile(null, market, true)).toEqual({ value: "—", sub: "little news this week · market: bad" });
    expect(moodTile(null, null, true)).toEqual({ value: "—", sub: "little news this week" });
    expect(moodTile(null, null, false)).toEqual({ value: "—", sub: "no news read yet" });
  });

  it("colours by the word, and leaves a mixed week without a side", () => {
    expect([yours, market, week(5, 5, 5, 0, "mixed"), week(6, 5, 5, 6, "mixed")].map(moodTone)).toEqual([
      "bullish", "bearish", "neutral", "neutral",
    ]);
  });
});

describe("the News page's Mood panel", () => {
  const report = {
    as_of: "2026-12-29", tickers: 3, bullish: 1, neutral: 1, bearish: 0, unrated: 1, avg_score: 0.2,
    weighted_score: 0.3, label: "bullish", flips: [], market: null, history: [], names: [],
    yours_week: yours, market_week: market,
    trend: [{ date: "2026-12-28", yours: 10, market: -50 }, { date: "2026-12-29", yours: 20, market: -60 }],
  } as MoodReport;
  const html = (over = {}) =>
    renderToStaticMarkup(
      <MemoryRouter><MoodPanel mood={{ data: { ...report, ...over }, error: null }} /></MemoryRouter>,
    );

  it("shows both sides with the counts behind their word", () => {
    const got = html();
    expect(got).toContain("20 good · 20 neutral · 10 bad");
    expect(got).toContain("1 good · 2 neutral · 7 bad");
    expect(got).not.toContain("+0.20"); // the average is not the mood any more
  });

  it("says when one side had too little news", () => {
    expect(html({ yours_week: null })).toContain("too little news");
  });
});
