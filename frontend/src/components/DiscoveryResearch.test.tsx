import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import { api, Candidate } from "../api/client";
import { CandidateResearch, ResearchStore, createResearchStore } from "./DiscoveryResearch";

function candidate(over: Partial<Candidate> = {}): Candidate {
  return {
    id: 7,
    ticker: "ZZP",
    name: "ZZP Holdings",
    source: "gap",
    theme: "grid storage",
    thesis: "cheap, growing",
    evidence_url: "",
    evidence_title: "",
    has_rationale: true,
    last_price: 12.5,
    currency: "USD",
    sector: "Utilities",
    market_cap: null,
    pe_ratio: null,
    dividend_yield_pct: null,
    week52_low: null,
    week52_high: null,
    status: "new",
    dismiss_reason: null,
    created_at: "2026-11-10T10:00:00",
    resolved_at: null,
    ...over,
  };
}

/** A fetch the test settles by hand. */
function deferred() {
  let resolve!: (v: string) => void;
  let reject!: (e: Error) => void;
  const promise = new Promise<string>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

const flush = () => new Promise((r) => setTimeout(r, 0));

afterEach(() => vi.restoreAllMocks());

describe("ResearchStore", () => {
  it("loads a candidate's text once, the first time its card opens", async () => {
    const pending = deferred();
    const fetchText = vi.fn(() => pending.promise);
    const store = new ResearchStore(fetchText);
    const seen: number[] = [];
    store.subscribe(() => seen.push(store.getVersion()));

    expect(store.get(7)).toBeUndefined();
    store.open(7);
    store.open(7); // opened again while loading
    expect(store.get(7)).toEqual({ status: "loading" });
    pending.resolve("## Chain\nThe case.");
    await flush();
    expect(store.get(7)).toEqual({ status: "done", text: "## Chain\nThe case." });
    store.open(7); // closed and opened again: kept
    expect(fetchText).toHaveBeenCalledTimes(1);
    expect(fetchText).toHaveBeenCalledWith(7);
    expect(seen.length).toBe(2); // loading, then done
  });

  it("keeps an error until a retry, which loads again", async () => {
    let fail = true;
    const fetchText = vi.fn(() =>
      fail ? Promise.reject(new Error("HTTP 502")) : Promise.resolve("The case.")
    );
    const store = new ResearchStore(fetchText);
    store.open(7);
    await flush();
    expect(store.get(7)).toEqual({ status: "error", error: "HTTP 502" });
    store.open(7); // re-opening the card does not hammer the server
    expect(fetchText).toHaveBeenCalledTimes(1);
    fail = false;
    store.open(7, true);
    await flush();
    expect(store.get(7)).toEqual({ status: "done", text: "The case." });
    expect(fetchText).toHaveBeenCalledTimes(2);
  });

  it("asks for one candidate, never the whole list again", async () => {
    const one = vi
      .spyOn(api, "discoveryCandidate")
      .mockResolvedValue(candidate({ rationale: "The case.", has_rationale: undefined }));
    const list = vi.spyOn(api, "discovery");
    const store = createResearchStore();
    store.open(7);
    await flush();
    expect(one).toHaveBeenCalledTimes(1);
    expect(one).toHaveBeenCalledWith(7);
    expect(list).not.toHaveBeenCalled();
    expect(store.get(7)).toEqual({ status: "done", text: "The case." });
  });
});

describe("CandidateResearch", () => {
  const noop = () => {};

  it("offers the write-up behind its toggle before anything loads", () => {
    const html = renderToStaticMarkup(
      <CandidateResearch candidate={candidate()} state={undefined} onOpen={noop} onRetry={noop} />
    );
    expect(html).toContain("<details");
    expect(html).toContain("Why — chain, numbers, bear case");
    expect(html).not.toContain("Loading");
  });

  it("shows a quiet loading line, then the text", () => {
    const loading = renderToStaticMarkup(
      <CandidateResearch candidate={candidate()} state={{ status: "loading" }} onOpen={noop} onRetry={noop} />
    );
    expect(loading).toContain("Loading the research…");
    const done = renderToStaticMarkup(
      <CandidateResearch
        candidate={candidate()}
        state={{ status: "done", text: "**Bear case:** dilution." }}
        onOpen={noop}
        onRetry={noop}
      />
    );
    expect(done).toContain("dilution.");
    expect(done).not.toContain("Loading");
  });

  it("shows an error line with a retry", () => {
    const html = renderToStaticMarkup(
      <CandidateResearch
        candidate={candidate()}
        state={{ status: "error", error: "HTTP 502" }}
        onOpen={noop}
        onRetry={noop}
      />
    );
    expect(html).toContain("Couldn&#x27;t load the research: HTTP 502");
    expect(html).toContain(">Retry</button>");
  });

  it("uses a text the row already carries (a promoted or dismissed row)", () => {
    const html = renderToStaticMarkup(
      <CandidateResearch
        candidate={candidate({ rationale: "Inline case.", has_rationale: undefined })}
        state={undefined}
        onOpen={noop}
        onRetry={noop}
      />
    );
    expect(html).toContain("Inline case.");
  });

  it("says unresearched, as before, when there is no write-up", () => {
    for (const c of [candidate({ has_rationale: false }), candidate({ has_rationale: undefined, rationale: null })]) {
      const html = renderToStaticMarkup(
        <CandidateResearch candidate={c} state={undefined} onOpen={noop} onRetry={noop} />
      );
      expect(html).toContain("Unresearched — found by the old funnel; snippet thesis only");
      expect(html).not.toContain("<details");
    }
  });
});
