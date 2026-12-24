import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { AdviceCall, TodayQuote } from "../api/client";
import { TradeSlotsChip, orderTicket, parseSize } from "./CallActions";
import { fmtDay } from "./CallRegistry";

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
    note: "",
    ...over,
  };
}

function quote(over: Partial<TodayQuote> = {}): TodayQuote {
  return {
    price: 28,
    currency: "USD",
    day_change_pct: 0,
    extended: null,
    to_level_pct: null,
    held_qty: 12.5,
    weight_pct: 8,
    ...over,
  };
}

describe("parseSize", () => {
  it("reads the lens's sizing words", () => {
    expect(parseSize("to ~8%")).toMatchObject({ kind: "weight", value: 8 });
    expect(parseSize("to 3%")).toMatchObject({ kind: "weight", value: 3 });
    expect(parseSize("~1/3")).toMatchObject({ kind: "fraction", value: 1 / 3 });
    expect(parseSize("half")).toMatchObject({ kind: "fraction", value: 0.5 });
    expect(parseSize("full position")).toMatchObject({ kind: "fraction", value: 1 });
    expect(parseSize("~$100 staged")).toMatchObject({ kind: "amount", value: 100, currency: "USD" });
    expect(parseSize("€1,200")).toMatchObject({ kind: "amount", value: 1200, currency: "EUR" });
    expect(parseSize("~CHF 100")).toMatchObject({ kind: "amount", value: 100, currency: "CHF" });
    expect(parseSize("~100 chf")).toMatchObject({ kind: "amount", value: 100, currency: "CHF" });
    expect(parseSize("5 shares")).toMatchObject({ kind: "shares", value: 5 });
    expect(parseSize("~3%")).toMatchObject({ kind: "unknown" }); // portfolio or position? not guessed
    expect(parseSize("")).toMatchObject({ kind: "unknown" });
  });
  it("reads thousands", () => {
    expect(parseSize("~$1.5k staged")).toEqual({ kind: "amount", value: 1500, currency: "USD" });
    expect(parseSize("€2k")).toEqual({ kind: "amount", value: 2000, currency: "EUR" });
    expect(parseSize("~CHF 1.2k")).toEqual({ kind: "amount", value: 1200, currency: "CHF" });
    expect(parseSize("~1.5k usd")).toEqual({ kind: "amount", value: 1500, currency: "USD" });
    expect(parseSize("1,200 shares")).toEqual({ kind: "shares", value: 1200, currency: "" });
    expect(parseSize("1.2k shares")).toEqual({ kind: "shares", value: 1200, currency: "" });
    expect(parseSize("three quarters")).toEqual({ kind: "fraction", value: 0.75, currency: "" });
  });
});

describe("orderTicket", () => {
  it("turns an exit into a market sell of the whole position", () => {
    const t = orderTicket(call(), quote());
    expect(t).toMatchObject({ side: "SELL", order_type: "market", quantity: 12.5, limit_price: null });
    expect(t.text).toBe("SELL 12.5 MRK @ market");
    expect(t.hint).toBe("you hold 12.5 · full position");
  });
  it("sizes a trim to a target weight from the position and its weight", () => {
    const t = orderTicket(call({ action: "trim", size_hint: "to 3%" }), quote({ held_qty: 40, weight_pct: 8 }));
    expect(t.quantity).toBeCloseTo(25.7732, 4); // 40 × (8 − 3) / (8 × 0.97)
    expect(t.text).toBe("SELL 25.7732 MRK @ market");
    expect(t.hint).toContain("to 3% ≈ sell 25.7732");
    const under = orderTicket(call({ action: "trim", size_hint: "to 10%" }), quote({ held_qty: 40, weight_pct: 8 }));
    expect(under.quantity).toBeNull();
    expect(under.hint).toContain("already at or under 10%");
  });
  it("lands on the target weight, although selling shrinks the total too", () => {
    // 400 of 1,000 held at 1 each (40%). To 20%: sell 250, 150 of 750 are left.
    const t = orderTicket(call({ action: "trim", size_hint: "to 20%" }), quote({ price: 1, held_qty: 400, weight_pct: 40 }));
    expect(t.quantity).toBe(250);
    expect((400 - 250) / (1000 - 250)).toBe(0.2);
  });
  it("sells the stated part of a call stored as an exit with a partial size", () => {
    const exit = (size_hint: string, over: Partial<TodayQuote> = {}) =>
      orderTicket(call({ size_hint }), quote({ held_qty: 30, ...over })).quantity;
    expect(exit("half now")).toBe(15);
    expect(exit("4 shares")).toBe(4);
    expect(exit("~$140")).toBe(5);
    expect(exit("to 4%", { weight_pct: 8 })).toBeCloseTo(15.625, 4);
    // All of it, or a size that says nothing about how much: the position.
    expect(exit("full position")).toBe(30);
    expect(exit("entirely")).toBe(30);
    expect(exit("")).toBe(30);
    expect(exit("~8.5%")).toBe(30);
  });
  it("does not size a sale from an amount in another currency", () => {
    const t = orderTicket(call({ action: "trim", size_hint: "~€140" }), quote({ held_qty: 30 }));
    expect(t.quantity).toBeNull();
    expect(t.hint).toContain("the quote is in USD; convert before sizing");
    expect(t.text).toBe("SELL MRK for ~€140 @ market");
  });
  it("sizes a fraction, an amount and a share count", () => {
    expect(orderTicket(call({ action: "trim", size_hint: "~1/3" }), quote({ held_qty: 30 })).quantity).toBe(10);
    expect(orderTicket(call({ action: "trim", size_hint: "~$140" }), quote({ price: 28, held_qty: 30 })).quantity).toBe(5);
    expect(orderTicket(call({ action: "trim", size_hint: "4 shares" }), quote({ held_qty: 30 })).quantity).toBe(4);
  });
  it("turns an anchored buy into a limit at the level, sized by the amount", () => {
    const t = orderTicket(
      call({ ticker: "CSCO", action: "buy", size_hint: "~$100 staged", level: 1318.40 }),
      quote({ price: 1340, to_level_pct: -1.6119, held_qty: null, weight_pct: null })
    );
    expect(t.side).toBe("BUY");
    expect(t.order_type).toBe("limit");
    expect(t.limit_price).toBeCloseTo(1318.40, 1);
    expect(t.quantity).toBeCloseTo(0.0746, 4);
    expect(t.text).toMatch(/^BUY 0\.0746 CSCO limit 1,318\.4/);
    expect(t.hint).toContain("≈ 0.0746 shares");
  });
  it("sizes a buy on a euro name from a size in euros", () => {
    const t = orderTicket(
      call({ ticker: "SAP.DE", action: "buy", size_hint: "~€86 staged", currency: "EUR" }),
      quote({ currency: "EUR", price: 258, held_qty: null }),
    );
    expect(t.quantity).toBeCloseTo(0.3333, 4);
    expect(t.text).toBe("BUY 0.3333 SAP.DE @ market");
  });
  it("leaves the quantity open when it cannot be derived, and says why", () => {
    const noPrice = orderTicket(call({ action: "buy", size_hint: "~$100" }), quote({ price: null, held_qty: null }));
    expect(noPrice.quantity).toBeNull();
    expect(noPrice.text).toBe("BUY MRK for ~$100 @ market");
    expect(noPrice.hint).toContain("no live price");
    const fx = orderTicket(call({ action: "buy", size_hint: "€200" }), quote({ currency: "USD", held_qty: null }));
    expect(fx.quantity).toBeNull();
    expect(fx.hint).toContain("convert before sizing");
    const noPos = orderTicket(call(), quote({ held_qty: null, weight_pct: null }));
    expect(noPos.quantity).toBeNull();
    expect(noPos.hint).toBe("position not found in the trade log");
    expect(orderTicket(call({ action: "trim", size_hint: "~3%" }), quote({ held_qty: 30 })).hint).toContain("size the trim yourself");
  });
});

describe("TradeSlotsChip", () => {
  it("counts used, resting and free slots and names the renewal day", () => {
    const html = renderToStaticMarkup(
      <TradeSlotsChip slots={{ budget: 12, used: 3, resting: 1, remaining: 8, period_start: "2026-08-20", renews_on: "2026-09-20" }} />
    );
    expect(html).toContain("Free trades: 3 of 12 used · 1 waiting · 8 free · renews " + fmtDay("2026-09-20"));
    expect(html).toContain("today-status open");
    const tight = renderToStaticMarkup(
      <TradeSlotsChip slots={{ budget: 12, used: 12, resting: 0, remaining: 0, period_start: "2026-08-20", renews_on: "2026-09-20" }} />
    );
    expect(tight).toContain("today-status closed");
    expect(renderToStaticMarkup(<TradeSlotsChip slots={null} />)).toBe("");
  });
});
