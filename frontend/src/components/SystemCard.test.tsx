import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import { ClaudeStatus, DataStatus } from "../api/client";
import { fmtStamp, todayLocalISO } from "../format";
import { SystemCardView, fmtBytes, systemRows } from "./SystemCard";

// What a folding panel holds is checked here open; the folding has its own test.
vi.mock("./PhoneFold", () => ({
  default: (p: { title: unknown; children: unknown }) => (
    <section>
      <h3>{p.title as string}</h3>
      {p.children as string}
    </section>
  ),
}));

function status(over: Partial<DataStatus> = {}): DataStatus {
  return {
    version: "abc1234 2026-11-14T10:00:00Z",
    started_at: "2026-11-15T08:00:00+00:00",
    quote_ttl_seconds: 960,
    history_ttl_seconds: 900,
    info_ttl_seconds: 900,
    last_quote_fetch: null,
    last_history_fetch: null,
    last_info_fetch: null,
    last_background_refresh: "2026-11-15T09:45:00+00:00",
    last_snapshot: "2026-11-15",
    last_backup: "2026-11-15",
    last_backup_bytes: 125_400_000,
    last_alert_check: "2026-11-15T09:45:01+00:00",
    last_alert_push: null,
    alert_push_error: null,
    price_store_rows: 48213,
    macro_calendar_ends: "2027-12-15",
    llm_busy: null,
    server_time: "2026-11-15T10:00:00+00:00",
    ...over,
  };
}

const READABLE: ClaudeStatus = {
  installed: true,
  version: "2.1.325",
  logged_in: true,
  plan: "max",
  auth_method: "claude.ai",
  usage: { session_pct: 23, session_resets_at: null, week_pct: 41, week_resets_at: null },
  plan_meters: "readable",
  today: { date: "2026-11-15", calls: 0, cost_usd: 0, by_model: {} },
};

function row(rows: ReturnType<typeof systemRows>, label: string) {
  const found = rows.find((r) => r.label === label);
  if (!found) throw new Error(`no row ${label}`);
  return found;
}

describe("systemRows", () => {
  it("has every row the card promises, in order", () => {
    expect(systemRows(status(), READABLE, false).map((r) => r.label)).toEqual([
      "Version",
      "Up since",
      "Last price refresh",
      "Last alert check",
      "Last backup",
      "Last snapshot",
      "Last dividend check",
      "Macro calendar ends",
      "Plan meters",
      "Last Discord push",
      "Price store",
    ]);
  });

  it("shows the daily dividend and split read, and warns when a holding failed", () => {
    // An older backend sends neither field.
    expect(row(systemRows(status(), READABLE, false), "Last dividend check")).toEqual({
      label: "Last dividend check",
      value: "never",
    });
    const read = status({ last_dividend_check: "2026-11-17T06:00:00+00:00", dividend_check_failed: [] });
    expect(row(systemRows(read, READABLE, false), "Last dividend check").value).toBe(
      fmtStamp("2026-11-17T06:00:00+00:00")
    );
    const failed = systemRows({ ...read, dividend_check_failed: ["AAA", "BBB"] }, READABLE, false);
    expect(row(failed, "Last dividend check")).toEqual({
      label: "Last dividend check",
      value: `${fmtStamp("2026-11-17T06:00:00+00:00")} · couldn't read AAA, BBB`,
      warn: true,
    });
  });

  it("shows times in local time with the app's helpers", () => {
    const rows = systemRows(status(), READABLE, false);
    expect(row(rows, "Version").value).toBe(`abc1234 · ${fmtStamp("2026-11-14T10:00:00Z")}`);
    expect(row(rows, "Up since").value).toBe(fmtStamp("2026-11-15T08:00:00+00:00"));
    expect(row(rows, "Last price refresh").value).toBe(fmtStamp("2026-11-15T09:45:00+00:00"));
    // Bare days read at local midnight, in the viewer's locale; the year
    // shows only when it is not this one.
    const day = (iso: string, opts: Intl.DateTimeFormatOptions) =>
      new Date(iso + "T00:00:00").toLocaleDateString(undefined, opts);
    const today = todayLocalISO();
    const later = `${new Date().getFullYear() + 2}-12-15`;
    const dated = systemRows(
      status({ last_backup: today, macro_calendar_ends: later }),
      READABLE,
      false
    );
    expect(row(dated, "Last backup").value).toBe(
      `${day(today, { day: "numeric", month: "short" })} · 125.4 MB`
    );
    expect(row(dated, "Macro calendar ends").value).toBe(
      day(later, { day: "numeric", month: "short", year: "numeric" })
    );
    expect(row(rows, "Plan meters").value).toBe("Readable");
    expect(row(rows, "Price store").value).toMatch(/^48[,.  ]?213 rows$/);
  });

  it("reads never or none for what has not happened, never null", () => {
    const rows = systemRows(
      status({
        last_background_refresh: null,
        last_alert_check: null,
        last_backup: null,
        last_backup_bytes: null,
        last_snapshot: null,
        version: "dev",
      }),
      READABLE,
      false
    );
    expect(row(rows, "Version").value).toBe("dev");
    expect(row(rows, "Last price refresh").value).toBe("never");
    expect(row(rows, "Last alert check").value).toBe("never");
    expect(row(rows, "Last backup").value).toBe("none");
    expect(row(rows, "Last snapshot").value).toBe("none");
    expect(row(rows, "Last Discord push").value).toBe("never");
    for (const r of rows) expect(r.value).not.toMatch(/null|undefined|NaN/);
  });

  it("shows the Discord error rather than an older push, and never the webhook", () => {
    const rows = systemRows(
      status({
        last_alert_push: "2026-11-14T08:00:00+00:00",
        alert_push_error: "Discord answered HTTP 404",
      }),
      READABLE,
      false
    );
    expect(row(rows, "Last Discord push")).toMatchObject({
      value: "Failed: Discord answered HTTP 404",
      warn: true,
    });
    const ok = systemRows(status({ last_alert_push: "2026-11-14T08:00:00+00:00" }), READABLE, false);
    expect(row(ok, "Last Discord push").value).toBe(fmtStamp("2026-11-14T08:00:00+00:00"));
  });

  it("says the plan meters can't be read in the notice's words", () => {
    const unreadable = { ...READABLE, usage: null, plan_meters: "unreadable" as const };
    expect(row(systemRows(status(), unreadable, false), "Plan meters")).toEqual({
      label: "Plan meters",
      value: "Plan meters can't be read: the guard is off",
      warn: true,
    });
    expect(row(systemRows(status(), unreadable, true), "Plan meters").value).toBe(
      "Plan meters can't be read: the sweep is paused"
    );
    expect(row(systemRows(status(), null, false), "Plan meters").value).toBe("Checking…");
  });
});

describe("fmtBytes", () => {
  it("reads as a person would", () => {
    expect(fmtBytes(0)).toBe("0 B");
    expect(fmtBytes(900)).toBe("900 B");
    expect(fmtBytes(52_300)).toBe("52 KB");
    expect(fmtBytes(4_560_000)).toBe("4.6 MB");
    expect(fmtBytes(125_400_000)).toBe("125.4 MB");
    expect(fmtBytes(2_100_000_000)).toBe("2.1 GB");
  });
});

describe("SystemCardView", () => {
  it("renders the rows, the download button and the restore line", () => {
    const html = renderToStaticMarkup(
      <SystemCardView rows={systemRows(status(), READABLE, false)} downloading={false} onDownload={() => {}} />
    );
    expect(html).toContain("<h3>System</h3>");
    expect(html).toContain("Last price refresh");
    expect(html).toContain(">Download backup</button>");
    expect(html).toContain("cometfolio restore");
  });

  it("shows the preparing state and the saved note", () => {
    const busy = renderToStaticMarkup(
      <SystemCardView rows={[]} downloading onDownload={() => {}} />
    );
    expect(busy).toContain("Preparing backup…");
    expect(busy).toContain("disabled");
    const done = renderToStaticMarkup(
      <SystemCardView rows={[]} downloading={false} onDownload={() => {}} note="Saved x.db.gz (1 MB)." />
    );
    expect(done).toContain("Saved x.db.gz (1 MB).");
  });
});
