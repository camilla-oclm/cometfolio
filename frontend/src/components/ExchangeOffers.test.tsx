import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, PairCandidate } from "../api/client";
import { pairOfferGap, pairOfferRows } from "../cashLedger";
import ExchangeOffers from "./ExchangeOffers";

function offer(over: Partial<PairCandidate> = {}): PairCandidate {
  return {
    date: "2026-03-02",
    withdrawal_id: 3,
    withdrawal_amount: -500,
    withdrawal_currency: "EUR",
    deposit_id: 4,
    deposit_amount: 538.5,
    deposit_currency: "USD",
    differs_pct: 0.28,
    ...over,
  };
}

const render = (offers: PairCandidate[]) =>
  renderToStaticMarkup(<ExchangeOffers offers={offers} onChanged={() => {}} onError={() => {}} />);

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ExchangeOffers", () => {
  it("offers each pair with a Dismiss beside the exchange button", () => {
    const html = render([offer(), offer({ withdrawal_id: 5, deposit_id: 6, withdrawal_amount: -1000,
      withdrawal_currency: "USD", deposit_amount: 800, deposit_currency: "GBP", differs_pct: 0 })]);
    expect(html.match(/These were an exchange/g)).toHaveLength(2);
    expect(html.match(/>Dismiss</g)).toHaveLength(2);
    expect(html).toContain("2026-03-02: €500.00 out and $538.50 in, same day, 0.3% apart at that day&#x27;s rate.");
    expect(html).toContain("$1,000.00 out and £800.00 in, same day, the same at that day&#x27;s rate.");
    // A phone reader hears which pair each Dismiss is for.
    expect(html).toContain('aria-label="Dismiss: €500.00 out and $538.50 in on 2026-03-02 are not one exchange"');
  });

  it("says nothing about the rate when none is stored, and nothing at all with no offers", () => {
    expect(render([offer({ differs_pct: null })])).toContain("$538.50 in, same day. Is this one exchange?");
    expect(render([])).toBe("");
  });
});

describe("the offer's words", () => {
  it("names the rows without a minus and the gap only when known", () => {
    expect(pairOfferRows(offer())).toBe("€500.00 out and $538.50 in");
    expect(pairOfferGap(offer({ differs_pct: 2.94 }))).toBe("2.9% apart at that day's rate");
    expect(pairOfferGap(offer({ differs_pct: 0.01 }))).toBe("the same at that day's rate");
    expect(pairOfferGap(offer({ differs_pct: undefined }))).toBeNull();
  });
});

describe("api.dismissPairCandidate", () => {
  it("posts the pair to the dismiss endpoint", async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetch);
    await expect(api.dismissPairCandidate(3, 4)).resolves.toBeUndefined();
    expect(fetch).toHaveBeenCalledTimes(1);
    const [path, init] = fetch.mock.calls[0];
    expect(path).toBe("/api/cashflows/pair-candidates/dismiss");
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body)).toEqual({ withdrawal_id: 3, deposit_id: 4 });
  });
});
