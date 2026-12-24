import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { ClaudeStatus, PlanMeters } from "../api/client";
import { ClaudeStatusLine } from "../pages/SettingsPage";
import {
  METERS_GUARD_OFF,
  METERS_SWEEP_PAUSED,
  PlanMetersNotice,
  metersNotice,
  metersRow,
} from "./PlanMeters";

function status(plan_meters: PlanMeters | null, over: Partial<ClaudeStatus> = {}): ClaudeStatus {
  return {
    installed: true,
    version: "2.1.325",
    logged_in: true,
    plan: "max",
    auth_method: "claude.ai",
    usage: plan_meters === "readable"
      ? { session_pct: 23, session_resets_at: null, week_pct: 41, week_resets_at: null }
      : null,
    plan_meters,
    today: { date: "2026-11-15", calls: 0, cost_usd: 0, by_model: {} },
    ...over,
  };
}

describe("metersNotice", () => {
  it("says the guard is off when the meters can't be read and the switch is off", () => {
    expect(metersNotice(status("unreadable"), false)).toBe(
      "Plan meters can't be read: the guard is off"
    );
  });

  it("says the sweep is paused when the switch is on", () => {
    expect(metersNotice(status("unreadable"), true)).toBe(
      "Plan meters can't be read: the sweep is paused"
    );
  });

  it("is silent when the meters read, when there are none, and before the status loads", () => {
    for (const pause of [false, true]) {
      expect(metersNotice(status("readable"), pause)).toBeNull();
      expect(metersNotice(status("not_applicable"), pause)).toBeNull();
      expect(metersNotice(status(null), pause)).toBeNull();
      expect(metersNotice(null, pause)).toBeNull();
    }
  });
});

describe("PlanMetersNotice", () => {
  it("renders the warning in the warning style, in both wordings", () => {
    const off = renderToStaticMarkup(
      <PlanMetersNotice status={status("unreadable")} pauseWhenUnreadable={false} />
    );
    expect(off).toContain('class="warn-note"');
    expect(off).toContain("Plan meters can&#x27;t be read: the guard is off");
    const paused = renderToStaticMarkup(
      <PlanMetersNotice status={status("unreadable")} pauseWhenUnreadable />
    );
    expect(paused).toContain("Plan meters can&#x27;t be read: the sweep is paused");
  });

  it("renders nothing when the meters read", () => {
    expect(
      renderToStaticMarkup(<PlanMetersNotice status={status("readable")} pauseWhenUnreadable={false} />)
    ).toBe("");
  });
});

describe("metersRow (the System card)", () => {
  it("uses the same words as the notice", () => {
    expect(metersRow(status("unreadable"), false)).toEqual({ text: METERS_GUARD_OFF, warn: true });
    expect(metersRow(status("unreadable"), true)).toEqual({ text: METERS_SWEEP_PAUSED, warn: true });
    expect(metersRow(status("readable"), true)).toEqual({ text: "Readable", warn: false });
    expect(metersRow(status("not_applicable", { logged_in: false }), false).text).toMatch(
      /^Not applicable/
    );
    expect(metersRow(null, false)).toEqual({ text: "Checking…", warn: false });
  });
});

describe("the AI card's status line", () => {
  it("shows the notice under the sign-in line when the meters can't be read", () => {
    const html = renderToStaticMarkup(
      <ClaudeStatusLine status={status("unreadable")} pauseWhenUnreadable={false} />
    );
    expect(html).toContain("Claude Code 2.1.325 · signed in · max plan");
    expect(html).toContain("the guard is off");
    expect(html).not.toContain("Plan used:");
  });

  it("shows the meters and no notice when they read", () => {
    const html = renderToStaticMarkup(
      <ClaudeStatusLine status={status("readable")} pauseWhenUnreadable={false} />
    );
    expect(html).toContain("Plan used: 5-hour 23%");
    expect(html).not.toContain("can&#x27;t be read");
  });
});
