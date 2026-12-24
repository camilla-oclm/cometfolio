import { useEffect, useState } from "react";
import { api, ClaudeStatus } from "../api/client";
import { PlanMetersNotice } from "./PlanMeters";
import { ErrorNote, Spinner } from "./ui";

function resetLabel(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return ` (resets ${d.toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })})`;
}

/** What the server's Claude Code CLI says about itself: installed, signed
 * in, plan, the plan meters (and whether they could be read) and today's
 * calls. Each read starts the CLI on the server, so it loads on its own after
 * the page; the AI card and the System card share this one call.
 * With `atOnce` false nothing starts until `load` is called. */
export function useClaudeStatus(atOnce = true) {
  const [status, setStatus] = useState<ClaudeStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function load(refresh = false) {
    setLoading(true);
    setError(null);
    try {
      setStatus(await api.claudeStatus(refresh));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (atOnce) void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return { status, error, loading, load };
}

export type ClaudeStatusState = ReturnType<typeof useClaudeStatus>;

/** The AI card's status block. `pauseWhenUnreadable` is the saved switch,
 * which decides how the unreadable-meters notice reads. */
export function ClaudeStatusLine({
  status,
  error = null,
  loading = false,
  onRefresh,
  pauseWhenUnreadable,
}: {
  status: ClaudeStatus | null;
  error?: string | null;
  loading?: boolean;
  onRefresh?: () => void;
  pauseWhenUnreadable: boolean;
}) {
  if (error) return <ErrorNote message={error} />;
  if (!status) return <Spinner label="Checking Claude Code…" />;
  const problem = !status.installed
    ? "Claude Code isn't installed on the computer that runs the app — install it, then sign in there with your own Claude plan."
    : !status.logged_in
      ? "Claude Code isn't signed in on the computer that runs the app — run `claude` in a terminal there and follow its sign-in."
      : null;
  const u = status.usage;
  return (
    <div style={{ fontSize: 13, marginTop: 8, marginBottom: 12 }}>
      {problem ? (
        <ErrorNote message={problem} />
      ) : (
        <div>
          Claude Code {status.version} · signed in
          {status.plan ? ` · ${status.plan} plan` : ""}
        </div>
      )}
      <PlanMetersNotice status={status} pauseWhenUnreadable={pauseWhenUnreadable} />
      {u && (
        <div className="muted">
          Plan used: 5-hour {u.session_pct}%{resetLabel(u.session_resets_at)}
          {u.week_pct != null && (
            <>
              {" "}
              · week {u.week_pct}%{resetLabel(u.week_resets_at)}
            </>
          )}
        </div>
      )}
      <div className="muted">
        Today: {status.today.calls} call{status.today.calls === 1 ? "" : "s"} · ≈$
        {status.today.cost_usd.toFixed(2)} if it were API-billed (the plan charges nothing per
        call)
      </div>
      {onRefresh && (
        <button type="button" className="quiet-sm" disabled={loading} style={{ marginTop: 6 }} onClick={onRefresh}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      )}
    </div>
  );
}

/** What anyone switching the AI on should know first: it leans on a service
 * and on terms this app does not control. The installer's `cometfolio claude`
 * says the same (packaging/cometfolio). */
export function ClaudeNotice() {
  return (
    <p className="muted" style={{ fontSize: 12, margin: "8px 0 0" }}>
      This uses your own Claude plan through Claude Code, which you sign in to yourself; the app
      never sees your login. Anthropic&apos;s terms don&apos;t say clearly whether an app may work this
      way, so the AI features may change or be removed in a later version. Everything else works
      without them. Not made or endorsed by Anthropic.
    </p>
  );
}
