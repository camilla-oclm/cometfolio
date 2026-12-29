import { MoodTally } from "./api/client";

/** The colour class of the week's word (`tone-text …` in news.css). */
export function moodTone(week: MoodTally): "bullish" | "neutral" | "bearish" {
  if (week.tone === "mixed") return "neutral";
  return week.net > 0 ? "bullish" : "bearish";
}

/** The Dashboard's tile: the week's word for your shares, the market's beside it. */
export function moodTile(yours: MoodTally | null, market: MoodTally | null, anyRated: boolean) {
  if (!yours && !market && !anyRated) return { value: "—", sub: "no news read yet" };
  const word = yours ? yours.tone[0].toUpperCase() + yours.tone.slice(1) : "—";
  return {
    value: word,
    sub: (yours ? "this week" : "little news this week") + (market ? ` · market: ${market.tone}` : ""),
  };
}
