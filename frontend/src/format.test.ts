import { sessionLabel } from "./format";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  fmtAge,
  fmtAsOf,
  fmtMoney,
  fmtMonth,
  fmtNum,
  fmtPct,
  fmtPct1,
  fmtSplit,
  isWeekendLocal,
  parseServerDate,
  setBaseCurrency, todayLocalISO } from "./format";

describe("parseServerDate", () => {
  it("reads a tz-naive server datetime as UTC (not local)", () => {
    // The bug this guards: SQLite datetimes serialize without an offset, and
    // new Date() would read them as local time. toISOString is always UTC, so
    // an unshifted 09:06 UTC proves the "append Z" fix.
    expect(parseServerDate("2026-07-21T09:06:21").toISOString()).toBe(
      "2026-07-21T09:06:21.000Z"
    );
  });

  it("leaves an offset-aware datetime untouched", () => {
    expect(parseServerDate("2026-07-21T09:06:21+00:00").toISOString()).toBe(
      "2026-07-21T09:06:21.000Z"
    );
    expect(parseServerDate("2026-07-21T09:06:21Z").toISOString()).toBe(
      "2026-07-21T09:06:21.000Z"
    );
  });

  it("leaves a bare date alone (UTC midnight)", () => {
    expect(parseServerDate("2026-07-21").toISOString()).toBe("2026-07-21T00:00:00.000Z");
  });
});

describe("fmtAge", () => {
  afterEach(() => vi.useRealTimers());

  it("bins recent / hours / days off a UTC-naive timestamp", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-07-21T12:00:00Z"));
    expect(fmtAge("2026-07-21T11:30:00")).toBe("now"); // 30 min
    expect(fmtAge("2026-07-21T09:00:00")).toBe("3h");
    expect(fmtAge("2026-07-19T12:00:00")).toBe("2d");
  });
});

describe("money / percent helpers", () => {
  it("signs percentages and shows — for null", () => {
    expect(fmtPct(2.5)).toBe("+2.50%");
    expect(fmtPct(-2.5)).toBe("-2.50%");
    expect(fmtPct(null)).toBe("—");
    expect(fmtPct1(11.11)).toBe("11.1%");
  });

  it("formats money incl. negatives and null", () => {
    setBaseCurrency("USD");
    expect(fmtMoney(null)).toBe("—");
    expect(fmtMoney(-1234.5)).toContain("1,234.5"); // grouped, negative handled
    expect(fmtNum(null)).toBe("—");
    expect(fmtNum(1234.5, 0)).toBe("1,235");
  });

  it("words a split ratio the way a broker notice does", () => {
    expect(fmtSplit(2)).toBe("2-for-1 split");
    expect(fmtSplit(1.5)).toBe("1.5-for-1 split");
    expect(fmtSplit(0.5)).toBe("1-for-2 reverse split");
    expect(fmtSplit(0.1)).toBe("1-for-10 reverse split"); // no float noise
  });
});

describe("todayLocalISO", () => {
  it("uses the local calendar day, not the UTC one", () => {
    // 00:30 local on the 3rd is still the 2nd in UTC for any zone east of Greenwich.
    const local = new Date(2026, 8, 3, 0, 30);
    expect(todayLocalISO(local)).toBe("2026-09-03");
  });
});

describe("isWeekendLocal", () => {
  it("is true on Saturday and Sunday, false on a weekday", () => {
    expect(isWeekendLocal(new Date(2026, 8, 5, 12))).toBe(true); // Saturday
    expect(isWeekendLocal(new Date(2026, 8, 6, 12))).toBe(true); // Sunday
    expect(isWeekendLocal(new Date(2026, 8, 4, 12))).toBe(false); // Friday
  });
});

describe("sessionLabel", () => {
  it("names the last trading day before the report's local day", () => {
    expect(sessionLabel("2026-09-05T10:00:00")).toMatch(/^after Fri,? (4 Sep|Sep 4) close$/); // Saturday → Friday
    expect(sessionLabel("2026-09-06T10:00:00")).toMatch(/Fri/); // Sunday → Friday
    expect(sessionLabel("2026-09-07T10:00:00")).toMatch(/Fri/); // Monday → Friday: the store never holds today's bar
    expect(sessionLabel("2026-09-08T10:00:00")).toMatch(/Mon/); // Tuesday → Monday
  });
});

describe("fmtMonth", () => {
  it("names the month and year of a YYYY-MM label", () => {
    const s = fmtMonth("2049-04");
    expect(s).toContain("2049");
    expect(s).toMatch(/apr/i);
  });
});

describe("fmtAsOf", () => {
  it("says as of the time of day the data was fetched", () => {
    const at = new Date("2026-11-14T14:05:00").getTime();
    expect(fmtAsOf(at)).toBe("as of " + new Date(at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" }));
    expect(fmtAsOf(at)).toMatch(/2:05|14:05/);
  });
  it("is empty before anything has loaded", () => {
    expect(fmtAsOf(null)).toBe("");
  });
});
