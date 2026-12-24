import { ClaudeStatus } from "../api/client";

/** The words for unreadable plan meters, shared by the AI card, the One
 * Button panel and the System card. "Unreadable" means the server's Claude
 * Code is signed in on a plan but `/usage` gave nothing it understands, so
 * the sweep's usage guard cannot see the 5-hour and weekly meters. */
export const METERS_GUARD_OFF = "Plan meters can't be read: the guard is off";
export const METERS_SWEEP_PAUSED = "Plan meters can't be read: the sweep is paused";

/** The notice to show, or null when the meters read, when there are none to
 * read (no plan login) and while the status is still loading.
 * `pauseWhenUnreadable` is the saved Settings switch. */
export function metersNotice(
  status: Pick<ClaudeStatus, "plan_meters"> | null | undefined,
  pauseWhenUnreadable: boolean
): string | null {
  if (status?.plan_meters !== "unreadable") return null;
  return pauseWhenUnreadable ? METERS_SWEEP_PAUSED : METERS_GUARD_OFF;
}

/** The warning line itself, in the app's warning style; nothing when there
 * is nothing to say. */
export function PlanMetersNotice({
  status,
  pauseWhenUnreadable,
}: {
  status: Pick<ClaudeStatus, "plan_meters"> | null | undefined;
  pauseWhenUnreadable: boolean;
}) {
  const text = metersNotice(status, pauseWhenUnreadable);
  if (!text) return null;
  return (
    <div className="warn-note" role="status" style={{ marginBottom: 8 }}>
      ⚠ {text}
    </div>
  );
}

/** The System card's "Plan meters" value: the notice's own words when they
 * can't be read, else what holds. */
export function metersRow(
  status: ClaudeStatus | null | undefined,
  pauseWhenUnreadable: boolean
): { text: string; warn: boolean } {
  const notice = metersNotice(status, pauseWhenUnreadable);
  if (notice) return { text: notice, warn: true };
  if (!status) return { text: "Checking…", warn: false };
  if (status.plan_meters === "readable") return { text: "Readable", warn: false };
  const why = !status.installed
    ? "Claude Code isn't installed"
    : !status.logged_in
      ? "not signed in"
      : "this login has no plan meters";
  return { text: `Not applicable (${why})`, warn: false };
}
