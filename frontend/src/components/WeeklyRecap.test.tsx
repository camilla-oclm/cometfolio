import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { RecapResponse } from "../api/client";
import { fmtDay } from "./CallRegistry";
import { RecapBody } from "./WeeklyRecap";

const recap: RecapResponse = {
  week_start: "2026-08-31",
  week_end: "2026-09-06",
  generated_on: "2026-09-07",
  counts: { opened: 1, stood_down: 1 },
  items: [
    {
      call_id: 11,
      ticker: "NVDA",
      name: "NVIDIA",
      action: "buy",
      event: "stood_down",
      day: "2026-09-05",
      status: "superseded",
      aligned_pct: 1.04,
      note: "Stood down 5 Sep by a hold · +1.0% while it stood (from 205.40, close 27 Aug, to 4 Sep)",
    },
    {
      call_id: 14,
      ticker: "MCD",
      name: "McDonalds",
      action: "trim",
      event: "opened",
      day: "2026-08-31",
      status: "open",
      aligned_pct: 4.87,
      note: "Anchor 91.60 not offered yet (missed by 4.0%) · -4.9% since the call (from 87.10, close 28 Aug, to 4 Sep)",
    },
  ],
  open_calls: 4,
  unacted_open_calls: 2,
  unacted_open_avg_aligned_pct: 2.66,
  acting_calls: 8,
  acting_avg_aligned_pct: -1.19,
  acting_since: "2026-08-03",
  not_acting_calls: 2,
  not_acting_avg_aligned_pct: 2.66,
  as_of: "2026-09-04",
  calls_total: 14,
  summary:
    "Last week (31 Aug – 6 Sep): 1 opened, 1 stood down. 4 calls still open, 2 unexecuted (costing 2.7%/call so far). Acting on the advice has been worth -1.2%/call (8 calls, since 3 Aug); not acting has cost 2.7%/call so far (2 calls) — as of the 4 Sep close.",
};

describe("RecapBody", () => {
  it("renders the summary paragraph and one dated line per event with its note", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <RecapBody data={recap} />
      </MemoryRouter>
    );
    expect(html).toContain("Last week (31 Aug – 6 Sep): 1 opened, 1 stood down.");
    expect(html).toContain("not acting has cost 2.7%/call so far");
    expect(html).toContain("NVDA");
    expect(html).toContain("stood down");
    expect(html).toContain("Stood down 5 Sep by a hold");
    expect(html).toContain("MCD");
    expect(html).toContain(">opened<");
    expect(html).toContain("badge bullish"); // the buy
    expect(html).toContain("badge neutral"); // the trim
    expect(html).toContain(fmtDay("2026-09-05"));
    expect(html).toContain(fmtDay("2026-08-31"));
  });
});
