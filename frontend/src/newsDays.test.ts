import { describe, expect, it } from "vitest";
import type { MoodName } from "./api/client";
import { CHIPS_SHOWN, dayLabel, groupByDay, shownNames, sourceName } from "./newsDays";

const article = (published_at: string | null, fetched_at = "2024-05-10T12:00:00") => ({ published_at, fetched_at });

describe("groupByDay", () => {
  it("makes one block per day, newest first, and dates an undated article by its fetch", () => {
    const a = article("2024-05-08T12:00:00");
    const b = article("2024-05-09T12:00:00");
    const c = article("2024-05-08T13:00:00");
    const undated = article(null);
    expect(groupByDay([a, b, c, undated])).toEqual([
      { day: "2024-05-10", articles: [undated] },
      { day: "2024-05-09", articles: [b] },
      { day: "2024-05-08", articles: [a, c] },
    ]);
  });
});

it("names today and yesterday, also over a month's end", () => {
  const now = new Date(2024, 2, 1, 9);
  expect(dayLabel("2024-03-01", now)).toBe("Today");
  expect(dayLabel("2024-02-29", now)).toBe("Yesterday");
  expect(dayLabel("2024-02-28", now)).toContain("28");
  expect(dayLabel("2023-02-28", now)).toContain("2023");
});

it("drops the www of a source", () => {
  expect(sourceName("www.example.com")).toBe("example.com");
  expect(sourceName("Example Wire")).toBe("Example Wire");
  expect(sourceName("")).toBe("unknown source");
});

it("keeps the ticker being read among the chips when it is past the cut", () => {
  const names = Array.from({ length: CHIPS_SHOWN + 5 }, (_, i) => ({ ticker: `T${i}` }) as MoodName);
  const tickers = (current: string, all = false) => shownNames(names, current, all).map((n) => n.ticker);
  expect(tickers("T0")).toHaveLength(CHIPS_SHOWN);
  expect(tickers(`T${CHIPS_SHOWN + 2}`)).toEqual([...tickers("T0"), `T${CHIPS_SHOWN + 2}`]);
  expect(tickers("T0", true)).toHaveLength(CHIPS_SHOWN + 5);
});
