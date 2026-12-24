import { describe, expect, it } from "vitest";

import { renderToStaticMarkup } from "react-dom/server";

import { Fold, Hint, PageHead, extendedKind, hasExtendedPrints } from "./ui";

describe("extendedKind", () => {
  it("keys on `extended`, which outlives the session", () => {
    // Saturday: the price is still Friday's after-hours print while the
    // session has moved on to "closed" — the badge must survive that.
    expect(extendedKind({ extended: "post", session: "closed" })).toBe("post");
    expect(extendedKind({ extended: "pre", session: "pre" })).toBe("pre");
  });

  it("trusts an explicit null over a live session (print equals the close)", () => {
    expect(extendedKind({ extended: null, session: "post" })).toBeUndefined();
  });

  it("falls back to the session for a backend that predates the field", () => {
    expect(extendedKind({ session: "post" })).toBe("post");
    expect(extendedKind({ session: "pre" })).toBe("pre");
    expect(extendedKind({ session: "regular" })).toBeUndefined();
    expect(extendedKind({ session: "closed" })).toBeUndefined();
    expect(extendedKind({ session: null })).toBeUndefined();
  });
});

describe("hasExtendedPrints", () => {
  it("shows the Pre/AH column only while some price is an extended print", () => {
    expect(hasExtendedPrints([])).toBe(false);
    expect(
      hasExtendedPrints([
        { extended: null, session: "closed" },
        { extended: null, session: "regular" },
      ])
    ).toBe(false);
    expect(
      hasExtendedPrints([
        { extended: null, session: "closed" },
        { extended: "post", session: "closed" },
      ])
    ).toBe(true);
    // Older backend: the session alone still switches the column on.
    expect(hasExtendedPrints([{ session: "pre" }])).toBe(true);
  });
});

describe("Hint and Fold (2026-09-09 mobile review F1 / F8)", () => {
  it("renders a closed details with the info line as its summary and the copy inside", () => {
    const html = renderToStaticMarkup(<Hint>Long explanation.</Hint>);
    expect(html).toContain('<details class="hint"><summary');
    expect(html).toContain('<span class="hint-label"> how it works</span>');
    expect(html).toContain('<div class="hint-body">Long explanation.</div>');
    expect(html).not.toContain("<details open");
    expect(renderToStaticMarkup(<Hint label="what this does">x</Hint>)).toContain("what this does</span>");
  });

  it("folds its body behind a summary line, closed unless asked to open", () => {
    const closed = renderToStaticMarkup(<Fold summary="per ticker (53)">chips</Fold>);
    expect(closed).toContain('<details class="fold"><summary>per ticker (53)</summary>');
    expect(closed).toContain('<div class="fold-body">chips</div>');
    const open = renderToStaticMarkup(
      <Fold summary="s" defaultOpen className="small">
        body
      </Fold>
    );
    expect(open).toContain('<details class="fold small" open=""');
  });
});

describe("PageHead", () => {
  it("keeps the time apart from what stands before it", () => {
    const html = renderToStaticMarkup(<PageHead title="Goal" sub="in USD" at={Date.now()} />);
    // The style drops the time's leading dot only when the time comes first.
    expect(html).toContain('<span>in USD</span><span class="as-of"');
    expect(renderToStaticMarkup(<PageHead title="Watchlist" at={Date.now()} />)).toContain(
      '<p class="page-sub"><span class="as-of"',
    );
  });
});
