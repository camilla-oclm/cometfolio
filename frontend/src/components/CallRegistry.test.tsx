import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AdviceCall, ScorecardOverall } from "../api/client";
import {
  CallRow,
  TodayRecap,
  TodayTable,
  accountabilityTiles,
  adviserWords,
  basisText,
  costMarker,
  disputeState,
  disputesLine,
  fmtDay,
  isWaiting,
  nextCashText,
  openStatus,
  resolvedStatus,
  reviewBadge,
  sampleCaveat,
  windowEndDay,
  sessionsLeft,
  answerModes,
} from "./CallRegistry";

function call(over: Partial<AdviceCall> = {}): AdviceCall {
  return {
    id: 1,
    report_id: 1,
    kind: "moves",
    created_at: "2026-09-01T10:00:00",
    ticker: "MRK",
    name: "Merck",
    action: "exit",
    size_hint: "full position",
    rationale: "",
    price_at_call: 30,
    currency: "USD",
    last_affirmed_at: "2026-09-05T10:00:00",
    times_affirmed: 3,
    reversed_at: null,
    superseded_at: null,
    horizon_date: null,
    followed: "no",
    status: "open",
    lapsed_on: null,
    basis_date: "2026-09-04",
    as_of: "2026-09-04",
    act_by: "2026-09-10",
    ret_now_pct: -2,
    ret_90_pct: null,
    hit: true,
    excess_now_pct: null,
    excess_90_pct: null,
    hit_excess: null,
    level: null,
    declined_at: null,
    declined_reason: "",
    disputed_at: null,
    dispute: "",
    dispute_answer: "",
    dispute_answered_report_id: null,
    dispute_answered_at: null,
    dispute_outcome: null,
    review_verdict: null,
    review_verdict_text: "",
    review_report_id: null,
    reviewed_at: null,
    order_id: null,
    level_offered: null,
    never_offered: false,
    funding: "",
    acted_on: null,
    aligned_pct: 2,
    outcome: "unacted",
    level_gap_pct: null,
    note: "Unexecuted · cost so far -2.0% (from 30.00, close 4 Sep, to 4 Sep)",
    ...over,
  };
}

function overall(over: Partial<ScorecardOverall> = {}): ScorecardOverall {
  return {
    calls: 14,
    open_calls: 4,
    followed_calls: 8,
    ignored_calls: 0,
    lapsed_calls: 0,
    superseded_calls: 2,
    never_offered_calls: 0,
    scored: 14,
    hits: 7,
    hit_rate: 50,
    followed_avg_aligned_pct: -1.19,
    ignored_avg_aligned_pct: null,
    benchmark: "SPY",
    as_of: "2026-09-04",
    scored_excess: 14,
    hits_excess: 8,
    hit_rate_excess: 57.1,
    record_since: "2026-08-03",
    acting_since: "2026-08-03",
    not_acting_calls: 2,
    not_acting_open_calls: 2,
    not_acting_avg_aligned_pct: 2.66,
    not_acting_since: "2026-08-27",
    declined_calls: 0,
    declined_avg_aligned_pct: null,
    declined_since: null,
    disputes_raised: 0,
    disputes_answered: 0,
    disputes_changed: 0,
    ...over,
  };
}

// 2026-09-07 is a Monday; 09-10 Thursday; 09-12 Saturday.
describe("sessionsLeft", () => {
  it("counts weekdays after today up to the act-by day", () => {
    expect(sessionsLeft("2026-09-10", "2026-09-07")).toBe(3);
    expect(sessionsLeft("2026-09-08", "2026-09-07")).toBe(1);
    expect(sessionsLeft("2026-09-07", "2026-09-07")).toBe(0);
    // A Saturday act-by: the Friday is the last session.
    expect(sessionsLeft("2026-09-12", "2026-09-11")).toBe(0);
    expect(sessionsLeft("2026-09-04", "2026-09-07")).toBe(-1);
  });
});

describe("openStatus", () => {
  it("reads the deadline as sessions, urgency and closure", () => {
    expect(openStatus(call(), "2026-09-07")).toMatchObject({ text: "3 trading days left", tone: "open" });
    expect(openStatus(call(), "2026-09-09")).toMatchObject({ text: "1 trading day left", tone: "urgent" });
    expect(openStatus(call(), "2026-09-10")).toMatchObject({ text: "act today", tone: "urgent" });
    expect(openStatus(call(), "2026-09-14")).toMatchObject({
      text: "too late · not done",
      tone: "closed",
    });
    expect(openStatus(call({ followed: "order" }), "2026-09-14")).toMatchObject({
      text: "order placed",
      tone: "order",
    });
  });
});

describe("TodayTable", () => {
  it("renders ticker, action, size, level with distance, act-by, status and funding", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable
          today="2026-09-07"
          calls={[
            call({
              id: 2,
              ticker: "NVDA",
              name: "NVIDIA",
              action: "buy",
              size_hint: "~$100 staged",
              level: 187.40,
              level_offered: false,
              funding: "cash",
              act_by: "2026-09-12",
            }),
            call(),
          ]}
          quotes={{
            NVDA: {
              price: 230,
              currency: "USD",
              day_change_pct: 1.2,
              extended: null,
              to_level_pct: -6.86,
              held_qty: null,
              weight_pct: null,
            },
          }}
        />
      </MemoryRouter>
    );
    expect(html).toContain("NVDA");
    expect(html).toContain("~$100 staged");
    expect(html).toContain("187.4");
    expect(html).toContain("now 230");
    expect(html).toContain("from cash");
    expect(html).toContain("4 trading days left"); // Tue 8 … Fri 11: the Saturday act-by's last session is the Friday
    expect(html).toContain("3 trading days left"); // MRK, Thu 10
    expect(html).toContain("badge bullish"); // buy
    expect(html).toContain("badge bearish"); // exit
    // The phone fold carries the hidden columns inside the ticker cell.
    expect(html).toContain("full position");
    // The since-call column: the move with its dated basis, and the
    // unexecuted marker on the sell-side row nobody acted on (review U4).
    expect(html).toContain("-2.00%");
    expect(html).toContain(`from 30.00 · close ${fmtDay("2026-09-04")} → ${fmtDay("2026-09-04")}`);
    expect(html).toContain("cost-marker cost");
    expect(html).toContain("not done</span>");
    // The class hooks the phone card layout hangs on (2026-09-09): the
    // action badge top-right, the status chips in one wrapping row.
    expect(html).toContain('class="action-cell"');
    expect(html).toContain('class="status-cell"');
    expect(html).toContain('class="status-stack"');
  });
});

describe("TodayRecap (the Dashboard's compact face, 2026-09-09)", () => {
  it("renders one chip per call — ticker · action · status — each linking to the Advisor page, and nothing to act on", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <TodayRecap
          today="2026-09-07"
          calls={[
            call(),
            call({ id: 2, ticker: "NVDA", name: "NVIDIA", action: "buy", act_by: "2026-09-12", followed: "order", order_id: 7 }),
            call({ id: 3, ticker: "CSCO", action: "trim", act_by: "2026-09-01" }),
          ]}
        />
      </MemoryRouter>
    );
    expect(html.match(/href="\/advisor"/g)?.length).toBe(3);
    expect(html).toContain("<strong>MRK</strong>");
    expect(html).toContain('class="action bearish">exit<');
    expect(html).toContain('class="state open">3 trading days left<'); // Thu 10 Sep: three sessions out reads calm
    expect(html).toContain('class="action bullish">buy<');
    expect(html).toContain('class="state order">order placed<');
    expect(html).toContain('class="action neutral">trim<');
    expect(html).toContain('class="state closed">too late · not done<');
    // The hover carries the name, the size and the deadline.
    expect(html).toContain("Merck · Sell fully · full position · act by");
    // The recap reads; the Advisor page acts.
    expect(html).not.toContain(">Placed<");
    expect(html).not.toContain("SELL ");
    expect(html).not.toContain("<table");
  });
});

describe("TodayTable act column", () => {
  it("renders the order ticket and the Answer button only when the table can write", () => {
    const quotes = {
      MRK: { price: 28, currency: "USD", day_change_pct: 0, extended: null, to_level_pct: null, held_qty: 12.5, weight_pct: 8 },
    };
    const readOnly = renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable today="2026-09-07" calls={[call()]} quotes={quotes} />
      </MemoryRouter>
    );
    expect(readOnly).not.toContain("SELL 12.5 MRK @ market");
    expect(readOnly).not.toContain(">Declined<");
    const writable = renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable today="2026-09-07" calls={[call()]} quotes={quotes} onChanged={() => {}} />
      </MemoryRouter>
    );
    expect(writable).toContain("SELL 12.5 MRK @ market");
    // One button; which answer is picked in the form it opens.
    expect(writable).toContain(">Answer<");
    expect(writable).not.toContain(">Placed<");
    expect(readOnly).not.toContain(">Answer<");
  });
});

describe("answerModes", () => {
  it("offers what the call still takes, the likeliest first", () => {
    expect(answerModes(call())).toEqual(["placed", "filled", "declined", "disputed"]);
    // A resting order answers it already: what is left is the fill.
    expect(answerModes(call({ followed: "order", order_id: 7 }))).toEqual(["filled", "disputed"]);
    // One dispute at a time; the call still stands to be acted on.
    const awaiting = call({ disputed_at: "2026-09-07T10:00:00", dispute: "the 10-Q is the tell" });
    expect(answerModes(awaiting)).toEqual(["placed", "filled", "declined"]);
  });
});

describe("CallRow declined", () => {
  it("shows the declined status with its reasoned note and a Reconsider button when it can write", () => {
    const declined = call({
      status: "declined",
      outcome: "declined",
      declined_at: "2026-09-05T10:00:00",
      declined_reason: "waiting for the 10-Q",
      note: "Declined 5 Sep — “waiting for the 10-Q” · declining has cost 2.0% so far (from 30.00, close 4 Sep, to 4 Sep)",
    });
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <CallRow call={declined} onChanged={() => {}} />
      </MemoryRouter>
    );
    expect(html).toContain("declined");
    expect(html).toContain("waiting for the 10-Q");
    expect(html).toContain("Reconsider");
    expect(html).not.toContain("cost-marker"); // decided, not unexecuted
    const readOnly = renderToStaticMarkup(
      <MemoryRouter>
        <CallRow call={declined} />
      </MemoryRouter>
    );
    expect(readOnly).not.toContain("Reconsider");
  });
});

describe("costMarker", () => {
  it("marks only unacted sell-side calls, red for a fall and green for a rise", () => {
    expect(costMarker(call())).toMatchObject({ text: "not done · cost so far -2.00%", tone: "cost" });
    expect(costMarker(call({ ret_now_pct: 3.5 }))).toMatchObject({
      text: "not done · up +3.50% since",
      tone: "up",
    });
    // The 90-day verdict wins once it exists.
    expect(costMarker(call({ ret_90_pct: -9 }))?.text).toBe("not done · cost so far -9.00%");
    expect(costMarker(call({ action: "buy" }))).toBeNull();
    expect(costMarker(call({ outcome: "acted", followed: "yes" }))).toBeNull();
    expect(costMarker(call({ outcome: "untriggered", level: 25 }))).toBeNull();
    expect(costMarker(call({ ret_now_pct: null }))).toBeNull();
  });
});

describe("basisText", () => {
  it("names the two closes a row's return runs between", () => {
    // Dates render in the viewer's locale — the test's too.
    expect(basisText(call({ price_at_call: 18.5, basis_date: "2026-08-26" }))).toBe(
      `from 18.50 · close ${fmtDay("2026-08-26")} → ${fmtDay("2026-09-04")}`
    );
    expect(basisText(call({ price_at_call: 1448.264, basis_date: "2026-08-28" }))).toContain("from 1,448.26 ·");
    expect(basisText(call({ price_at_call: null, basis_date: null }))).toBe(`to ${fmtDay("2026-09-04")}`);
    expect(basisText(call({ as_of: null }))).toBe("");
  });
});

describe("CallRow", () => {
  it("carries the row's dated note and the marker beside the adviser's tick", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <CallRow call={call()} />
      </MemoryRouter>
    );
    expect(html).toContain("Unexecuted · cost so far -2.0% (from 30.00, close 4 Sep, to 4 Sep)");
    expect(html).toContain("cost-marker cost");
    expect(html).toContain("✓"); // the adviser was right on direction — graded apart from the account
    const followed = renderToStaticMarkup(
      <MemoryRouter>
        <CallRow
          call={call({
            outcome: "acted",
            followed: "yes",
            status: "followed",
            acted_on: "2026-09-02",
            note: "Followed 2 Sep · worth +2.0% since the call (from 30.00, close 4 Sep, to 4 Sep)",
          })}
        />
      </MemoryRouter>
    );
    expect(followed).toContain("Followed 2 Sep · worth +2.0%");
    expect(followed).not.toContain("cost-marker");
  });
});

describe("accountabilityTiles", () => {
  it("words the pair with its sign and dates both tiles", () => {
    const [acting, notActing] = accountabilityTiles(overall());
    expect(acting).toMatchObject({ label: "Acting was worth", value: "-1.19%", color: "var(--red)" });
    const aug3 = fmtDay("2026-08-03"), aug27 = fmtDay("2026-08-27"), sep4 = fmtDay("2026-09-04");
    expect(acting.sub).toBe(`per call · 8 calls followed · since ${aug3} · as of ${sep4}`);
    expect(notActing).toMatchObject({ label: "Not acting has cost", value: "2.66%", color: "var(--red)" });
    expect(notActing.sub).toBe(
      `per call · 2 unexecuted calls · 2 still open · since ${aug27} · as of ${sep4}`
    );
  });
  it("adds the declined tile only once a call was declined", () => {
    expect(accountabilityTiles(overall())).toHaveLength(2);
    const tiles = accountabilityTiles(
      overall({ declined_calls: 1, declined_avg_aligned_pct: 4.2, declined_since: "2026-09-01" })
    );
    expect(tiles).toHaveLength(3);
    expect(tiles[2]).toMatchObject({ label: "Declining has cost", value: "4.20%", color: "var(--red)" });
    expect(tiles[2].sub).toBe(`per call · 1 declined call · since ${fmtDay("2026-09-01")} · as of ${fmtDay("2026-09-04")}`);
    const saved = accountabilityTiles(overall({ declined_calls: 2, declined_avg_aligned_pct: -1 }))[2];
    expect(saved).toMatchObject({ label: "Declining has saved", value: "1.00%", color: "var(--green)" });
  });
  it("flips to 'saved' when the unacted calls would have lost, and says so when there are none", () => {
    const [, saved] = accountabilityTiles(overall({ not_acting_avg_aligned_pct: -3.1 }));
    expect(saved).toMatchObject({ label: "Not acting has saved", value: "3.10%", color: "var(--green)" });
    const [, none] = accountabilityTiles(
      overall({ not_acting_calls: 0, not_acting_open_calls: 0, not_acting_avg_aligned_pct: null, never_offered_calls: 1 })
    );
    expect(none).toMatchObject({ label: "Not acting", value: "—", color: "var(--muted)" });
    expect(none.sub).toBe("no unexecuted call · 1 untriggered anchor excluded");
  });
});

describe("sampleCaveat", () => {
  it("flags a thin record and goes quiet once the sample is real", () => {
    expect(sampleCaveat(overall(), "2026-09-06")).toBe(
      `14 calls over 34 days since ${fmtDay("2026-08-03")} — a thin sample: read the pair as a tendency, not a verdict.`
    );
    expect(sampleCaveat(overall({ calls: 40, record_since: "2026-01-05" }), "2026-09-06")).toBeNull();
    expect(sampleCaveat(overall({ record_since: null }), "2026-09-06")).toBeNull();
  });
});

describe("dispute (WP5b)", () => {
  it("is a flag, never a status: the state line reads awaiting, then answered with the record's outcome", () => {
    expect(disputeState(call())).toBeNull();
    const awaiting = call({ disputed_at: "2026-09-07T10:00:00", dispute: "the 10-Q is the tell" });
    expect(openStatus(awaiting, "2026-09-07").text).toBe("3 trading days left"); // the chip is untouched
    const a = disputeState(awaiting)!;
    expect(a.answered).toBe(false);
    expect(a.text).toContain("you disagreed on");
    expect(a.text).toContain("“the 10-Q is the tell” · the next Moves report answers");
    // A dispute on a call that resolved keeps the words without the wait.
    const settled = disputeState(call({ status: "declined", disputed_at: "2026-09-07T10:00:00", dispute: "why" }))!;
    expect(settled.text).not.toContain("awaiting");
    const answered = disputeState(
      call({
        disputed_at: "2026-09-07T10:00:00",
        dispute: "the 10-Q is the tell",
        dispute_answer: "MRK (Merck) — re-sized: the dispute has a point on the window.",
        dispute_answered_report_id: 103,
        dispute_answered_at: "2026-09-08T09:00:00",
        dispute_outcome: "changed",
      })
    )!;
    expect(answered.answered).toBe(true);
    expect(answered.text).toContain("in Moves report #103: re-sized");
  });

  it("renders the awaiting line with Withdraw, and the answer with its report link", () => {
    const quotes = {
      MRK: { price: 28, currency: "USD", day_change_pct: 0, extended: null, to_level_pct: null, held_qty: 12.5, weight_pct: 8 },
    };
    const plain = renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable today="2026-09-07" calls={[call()]} quotes={quotes} onChanged={() => {}} />
      </MemoryRouter>
    );
    expect(plain).not.toContain("dispute-line");

    const awaiting = call({ disputed_at: "2026-09-07T10:00:00", dispute: "the 10-Q is the tell" });
    const pending = renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable today="2026-09-07" calls={[awaiting]} quotes={quotes} onChanged={() => {}} />
      </MemoryRouter>
    );
    expect(pending).toContain("the next Moves report answers");
    expect(pending).toContain("Take it back");
    expect(pending).toContain(">Answer<"); // the call still stands to be acted on
    const readOnly = renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable today="2026-09-07" calls={[awaiting]} quotes={quotes} />
      </MemoryRouter>
    );
    expect(readOnly).toContain("the next Moves report answers");
    expect(readOnly).not.toContain("Take it back");

    const answered = call({
      disputed_at: "2026-09-07T10:00:00",
      dispute: "the 10-Q is the tell",
      dispute_answer: "MRK — kept: the cash burn is the tell.",
      dispute_answered_report_id: 103,
      dispute_answered_at: "2026-09-08T09:00:00",
      dispute_outcome: "kept",
    });
    const done = renderToStaticMarkup(
      <MemoryRouter>
        <CallRow call={answered} onChanged={() => {}} />
      </MemoryRouter>
    );
    expect(done).toContain("in Moves report #103: kept");
    expect(done).toContain("MRK — kept: the cash burn is the tell.");
    expect(done).toContain("/advisor?report=103");
    expect(done).not.toContain("Take it back");
    // The paragraph folds under a closed toggle: the verdict reads on the
    // state line, the answer on demand (it was eating the phone screen).
    expect(done).toContain('<details class="dispute-fold"><summary');
    expect(done).not.toContain("<details open");
  });

  it("words the accountability line both ways", () => {
    expect(disputesLine(overall())).toBeNull();
    expect(disputesLine(overall({ disputes_raised: 3, disputes_answered: 3, disputes_changed: 1 }))).toBe(
      "You disagreed with 3 suggestions · 3 answered · the adviser changed 1"
    );
    expect(disputesLine(overall({ disputes_raised: 1 }))).toBe(
      "You disagreed with 1 suggestion · 0 answered · the adviser changed 0"
    );
  });
});

describe("reviewBadge (WP4)", () => {
  it("wears the latest review's verdict on the row with its line as the hint", () => {
    expect(reviewBadge(call())).toBeNull();
    const agreed = reviewBadge(
      call({
        review_verdict: "agree",
        review_verdict_text: "MRK (Merck) exit — window ends Thursday",
        review_report_id: 99,
        reviewed_at: "2026-09-05T22:12:27",
      })
    )!;
    expect(agreed.text).toContain("✓ reviewed");
    expect(agreed.tone).toBe("open");
    expect(agreed.hint).toContain("agrees with this suggestion");
    expect(agreed.hint).toContain("window ends Thursday");
    const disputed = reviewBadge(call({ review_verdict: "dispute", review_verdict_text: "level is stale" }))!;
    expect(disputed.text).toBe("review disagrees");
    expect(disputed.tone).toBe("urgent");
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable today="2026-09-07" calls={[call({ review_verdict: "dispute", review_verdict_text: "level is stale" })]} />
      </MemoryRouter>
    );
    expect(html).toContain("review-badge");
    expect(html).toContain("review disagrees");
  });
});

describe("nextCashText (WP6)", () => {
  it("ties the deposit plan to the buy-side calls most urgent first", () => {
    const text = nextCashText({
      planned_monthly: 500,
      this_month_net: 200,
      this_month_remaining: 300,
      shortfall: 1200,
      monthly_gap: 200,
      window_months: 6,
      currency: "EUR",
      earmarks: [
        { call_id: 1, ticker: "CSCO", size_hint: "~$100 staged", act_by: "2026-09-18", funding: "" },
        { call_id: 2, ticker: "NVDA", size_hint: "~$100", act_by: null, funding: "cash" },
      ],
    });
    expect(text).toContain("Next deposit: €300 still due this month of the €500 plan · €1,200 behind over 6 months → meant for: CSCO ~$100 staged (by ");
    expect(text).toMatch(/\(by (18 Sep|Sep 18)\), then NVDA ~\$100$/);
    expect(
      nextCashText({ planned_monthly: 500, this_month_net: 500, this_month_remaining: 0, shortfall: 0, monthly_gap: 0, window_months: 3, currency: "USD", earmarks: [] })
    ).toBe("Next deposit: this month's $500 is in · on plan over 3 months → no suggestion to buy is waiting for it");
  });
});

describe("TodayTable resolved mode (the Scorecard's Resolved list, 2026-09-14)", () => {
  it("renders the Open list's row with the resolution as the chip and its day, and nothing to act on", () => {
    const followed = call({
      id: 3,
      ticker: "VZ",
      name: "Verizon",
      action: "buy",
      size_hint: "~$100 starter",
      status: "followed",
      followed: "yes",
      outcome: "acted",
      acted_on: "2026-09-10",
      note: "Followed 10 Sep · worth -0.8% since the call (from 58.35, close 9 Sep, to 11 Sep)",
    });
    const stoodDown = call({
      id: 4,
      ticker: "HON",
      status: "superseded",
      outcome: "withdrawn",
      superseded_at: "2026-09-10T09:15:00",
    });
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable calls={[followed, stoodDown]} resolved expandable onChanged={() => {}} />
      </MemoryRouter>
    );
    expect(html).toContain("✓ followed");
    expect(html).toContain("today-status done");
    expect(html).toContain("stood down");
    expect(html).toContain(">Closed<"); // the column that reads Act by on the Open list
    expect(html).not.toContain(">Act by<");
    expect(html).not.toContain("trading days left");
    // No ticket and no buttons, although the table can write (Reconsider
    // and the dispute line live in the expanded record).
    expect(html).not.toContain("Placed");
    expect(html).not.toContain("Filled");
    expect(html).not.toContain("class=\"ticket");
    // The same hooks the phone card layout hangs on as the Open list.
    expect(html).toContain('class="action-cell"');
    expect(html).toContain('class="status-cell"');
    expect(html).toContain('class="status-stack"');
  });

  it("dates the resolution from the record's own stamps", () => {
    expect(resolvedStatus(call({ status: "followed", followed: "yes", acted_on: "2026-09-10" }))).toMatchObject({
      text: "✓ followed",
      tone: "done",
      day: "2026-09-10",
    });
    expect(resolvedStatus(call({ status: "followed", followed: "partial", acted_on: "2026-09-10" })).text).toBe(
      "✓ followed (partly)"
    );
    expect(resolvedStatus(call({ status: "superseded", superseded_at: "2026-09-10T09:15:00" }))).toMatchObject({
      text: "stood down",
      tone: "open",
      day: "2026-09-10",
    });
    expect(resolvedStatus(call({ status: "reversed", reversed_at: "2026-09-08T10:00:00" })).day).toBe("2026-09-08");
    expect(resolvedStatus(call({ status: "lapsed", lapsed_on: "2026-09-04" })).day).toBe("2026-09-04");
    expect(resolvedStatus(call({ status: "declined", declined_at: "2026-09-05T10:00:00" })).day).toBe("2026-09-05");
    // Expired: 90 days from the call, or the stated event plus three days,
    // whichever comes first.
    expect(resolvedStatus(call({ status: "expired" })).day).toBe("2026-11-30");
    expect(resolvedStatus(call({ status: "expired", horizon_date: "2026-09-20" })).day).toBe("2026-09-23");
  });
});

describe("windowEndDay", () => {
  afterEach(() => vi.unstubAllEnvs());
  it("counts the 90 days from the local day of the UTC stamp, as the server does", () => {
    vi.stubEnv("TZ", "Europe/Paris");
    // 23:30 UTC on the 1st is half past midnight on the 2nd.
    expect(windowEndDay(call({ created_at: "2025-12-01T23:30:00", horizon_date: null }))).toBe("2026-03-02");
    expect(windowEndDay(call({ created_at: "2025-12-01T21:30:00", horizon_date: null }))).toBe("2026-03-01");
    expect(windowEndDay(call({ created_at: "2025-12-01T23:30:00", horizon_date: "2025-12-10" }))).toBe("2025-12-13");
  });
});

describe("a suggestion that waits for a day (2026-12-29)", () => {
  const waits = call({
    ticker: "CSCO",
    name: "Cisco",
    action: "buy",
    size_hint: "~$100",
    act_by: "2026-10-02",
    waits_for: "2026-09-17",
    act_from: "2026-09-18",
    conditional: true,
    terms: "after the 2026-09-17 print, only if sales grow 8% or better, from cash",
    reason: "orders have grown three quarters in a row",
  });
  const quotes = {
    CSCO: { price: 50, currency: "USD", day_change_pct: 0, extended: null, to_level_pct: null, held_qty: null, weight_pct: null },
  };
  const table = (c: AdviceCall, today: string) =>
    renderToStaticMarkup(
      <MemoryRouter>
        <TodayTable today={today} calls={[c]} quotes={quotes} onChanged={() => {}} />
      </MemoryRouter>
    );

  it("shows no order before that day, and says what it waits for", () => {
    const html = table(waits, "2026-09-17"); // the day itself still counts as before
    expect(html).toContain(`waits for ${fmtDay("2026-09-17")}`);
    expect(html).toContain("no order yet");
    expect(html).not.toContain("@ market");
    expect(html).not.toContain("trading days left");
    expect(html).toContain("Answer"); // passing or disagreeing is possible at any time
  });

  it("does not say no order beside one that is placed", () => {
    const html = table({ ...waits, followed: "order" }, "2026-09-07");
    expect(html).toContain("order placed");
    expect(html).not.toContain("no order yet");
  });

  it("shows the order from the next day on, with its condition", () => {
    const html = table(waits, "2026-09-18");
    expect(html).toContain("if the condition holds: ");
    expect(html).toContain("BUY 2 CSCO @ market");
    expect(html).toContain("10 trading days left");
    expect(table({ ...waits, conditional: false }, "2026-09-18")).not.toContain("if the condition holds");
  });

  it("gives the reason and the terms under the row", () => {
    const html = table(waits, "2026-09-07");
    expect(html).toContain("<strong>Why:</strong> Orders have grown three quarters in a row");
    expect(html).toContain(`After the ${fmtDay("2026-09-17")} print, only if sales grow 8% or better, from cash`);
    expect(table(call(), "2026-09-07")).not.toContain("why-row"); // neither: no empty line
    expect(table(call({ terms: "at market" }), "2026-09-07")).not.toContain("why-row"); // the order says it
  });

  it("reads dates in the adviser's words the way the row writes them", () => {
    expect(adviserWords("— after 2026-09-17, not 2026-99-99")).toBe(`After ${fmtDay("2026-09-17")}, not 2026-99-99`);
    expect(isWaiting({ act_from: null }, "2026-09-07")).toBe(false);
    expect(openStatus({ ...waits, followed: "order" }, "2026-09-07").text).toBe("order placed");
  });

  it("the deposit line says after, not by", () => {
    const text = nextCashText(
      {
        planned_monthly: 500, this_month_net: 500, this_month_remaining: 0, shortfall: 0, monthly_gap: 0,
        window_months: 3, currency: "USD",
        earmarks: [
          { call_id: 1, ticker: "CSCO", size_hint: "~$100", act_by: "2026-10-02", waits_for: "2026-09-17", act_from: "2026-09-18", funding: "next deposit" },
        ],
      },
      "2026-09-07"
    );
    expect(text).toContain(`meant for: CSCO ~$100 (after ${fmtDay("2026-09-17")})`);
  });
});
