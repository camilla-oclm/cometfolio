import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router";
import { describe, expect, it } from "vitest";

import { InvestorNote } from "../api/client";
import { NoteRow, noteScope, noteState } from "./InvestorNotes";

function note(over: Partial<InvestorNote> = {}): InvestorNote {
  return {
    id: 1,
    created_at: "2026-09-07T10:00:00",
    ticker: "MRK",
    text: "hold through the print, the 10-Q is the tell",
    standing: false,
    acknowledged_report_id: null,
    acknowledged_at: null,
    acknowledged_kind: null,
    acknowledged_kinds: [],
    archived_at: null,
    call_outcome: null,
    ...over,
  };
}

describe("noteState", () => {
  it("reads awaiting, then who acknowledged it and what the record shows", () => {
    expect(noteState(note())).toMatchObject({ pending: true, text: "awaiting the next report" });
    expect(noteState(note({ standing: true })).text).toBe("standing · rides every report");
    expect(
      noteState(
        note({
          acknowledged_report_id: 104,
          acknowledged_at: "2026-09-08T09:00:00",
          acknowledged_kind: "moves",
          acknowledged_kinds: ["moves"],
          call_outcome: "opened",
        })
      )
    ).toMatchObject({ pending: false, text: "acknowledged by Moves #104 · a MRK call opened" });
    expect(
      noteState(
        note({
          acknowledged_report_id: 103,
          acknowledged_kind: "review",
          acknowledged_kinds: ["review", "moves"],
          call_outcome: "none",
        })
      ).text
    ).toBe("acknowledged by Risk review #103 and Moves · no call");
    expect(
      noteState(
        note({ ticker: null, acknowledged_report_id: 103, acknowledged_kind: "review", acknowledged_kinds: ["review"], standing: true })
      ).text
    ).toBe("acknowledged by Risk review #103 · standing");
  });
});

describe("NoteRow", () => {
  it("renders the chip, the words, the state and the buttons it was given", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <NoteRow note={note({ standing: true })} onArchive={() => {}} />
      </MemoryRouter>
    );
    expect(html).toContain("/research?ticker=MRK");
    expect(html).toContain(">standing<");
    expect(html).toContain("hold through the print, the 10-Q is the tell");
    expect(html).toContain("rides every report");
    expect(html).toContain("Archive — out of every digest");
    const done = renderToStaticMarkup(
      <MemoryRouter>
        <NoteRow
          note={note({ ticker: null, acknowledged_report_id: 104, acknowledged_kind: "moves", acknowledged_kinds: ["moves"], archived_at: "2026-09-09T10:00:00" })}
          onUnarchive={() => {}}
          onDelete={() => {}}
        />
      </MemoryRouter>
    );
    expect(done).toContain(">portfolio<");
    expect(done).toContain("/advisor?report=104");
    expect(done).toContain("Restore");
    expect(done).toContain("Delete");
    expect(done).not.toContain("Archive — out of every digest");
  });
});

describe("notes on a theme (2026-11-02)", () => {
  it("maps the About choice to the API's scope", () => {
    expect(noteScope("portfolio", "ACME")).toEqual({ ticker: null, theme_id: null });
    expect(noteScope("ticker", " acme ")).toEqual({ ticker: "ACME", theme_id: null });
    expect(noteScope("ticker", "  ")).toEqual({ ticker: null, theme_id: null });
    expect(noteScope("theme:7", "ACME")).toEqual({ ticker: null, theme_id: 7 });
    expect(noteScope("theme:junk", "")).toEqual({ ticker: null, theme_id: null });
  });

  it("shows the theme on the row and what followed across its members", () => {
    const themed = note({ ticker: null, theme_id: 3, theme_name: "Robotics", theme_color: 2 });
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <NoteRow note={themed} />
      </MemoryRouter>
    );
    expect(html).toContain("Robotics");
    expect(html).toContain("theme-dot");
    expect(html).not.toContain(">portfolio<");
    const acked = { ...themed, acknowledged_report_id: 120, acknowledged_kind: "moves", acknowledged_kinds: ["moves"] };
    expect(noteState({ ...acked, call_outcome: "opened" }).text).toBe(
      "acknowledged by Moves #120 · a call in the theme opened"
    );
    expect(noteState({ ...acked, call_outcome: "none" }).text).toBe("acknowledged by Moves #120 · no call");
    const gone = renderToStaticMarkup(
      <MemoryRouter>
        <NoteRow note={{ ...themed, theme_name: null, theme_color: null }} />
      </MemoryRouter>
    );
    expect(gone).toContain("deleted theme");
  });
});
