import { useEffect, useRef, useState } from "react";
import { api, ClaudeStatus, OrchestratorStatus, OrchestratorStep } from "../api/client";
import { ErrorNote, Hint } from "./ui";
import CollapsePanel from "./CollapsePanel";
import { PlanMetersNotice, metersNotice } from "./PlanMeters";
import { fmtTime } from "../format";

const POLL_MS = 2000;

const RUN_STATE_BADGE: Record<string, { text: string; color: string }> = {
  running: { text: "Running", color: "var(--st-run)" },
  done: { text: "Done", color: "var(--st-ok)" },
  done_with_warnings: { text: "Done — with warnings", color: "var(--st-warn)" },
  stopped: { text: "Stopped", color: "var(--muted)" },
  error: { text: "Error", color: "var(--st-err)" },
};

// Icons match the pages each step lives on (News sweep, the brief, Discovery,
// the lenses).
const STEP_ICONS: Record<string, string> = {
  sweep: "🧹",
  brief: "🗞️",
  discovery: "🧭",
  review: "🏛️",
  moves: "♟️",
  journal: "📔",
};

function stepChip(
  step: OrchestratorStep,
  run: OrchestratorStatus
): { text: string; color: string; title?: string } {
  switch (step.status) {
    case "running":
      if (step.key === "sweep" && run.sweep_total > 0)
        return {
          text: `↻ ${run.sweep_completed}/${run.sweep_total}`,
          color: "var(--st-run)",
          title: run.sweep_ticker ? `On ${run.sweep_ticker}` : undefined,
        };
      return { text: "↻ running", color: "var(--st-run)" };
    case "done":
      return { text: "✓ done", color: "var(--st-ok)", title: step.detail ?? undefined };
    case "error":
      return { text: "✕ error", color: "var(--st-err)", title: step.error ?? undefined };
    case "skipped":
      // A skip-aware step carries its why ("Nothing material since …");
      // stop-path skips have no detail and stay a bare "skipped".
      return {
        text: step.detail ? `— skipped · ${step.detail}` : "— skipped",
        color: "var(--muted)",
        title: step.detail ?? undefined,
      };
    default:
      return { text: "·", color: "var(--muted)", title: "Waiting" };
  }
}

function fmtElapsed(startIso: string, endIso: string | null): string {
  const end = endIso ? new Date(endIso).getTime() : Date.now();
  const total = Math.max(0, Math.round((end - new Date(startIso).getTime()) / 1000));
  const m = Math.floor(total / 60);
  return m > 0 ? `${m}m ${total % 60}s` : `${total}s`;
}

/** "12:04" today, "Tue 9 Sep, 12:04" on any earlier day. */
function fmtWhen(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  const time = fmtTime(d);
  return d.toDateString() === new Date().toDateString()
    ? time
    : `${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}, ${time}`;
}

export function StepChips({ steps, run }: { steps: OrchestratorStep[]; run: OrchestratorStatus }) {
  return (
    <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 10 }}>
      {steps.map((step) => {
        const chip = stepChip(step, run);
        return (
          <span
            key={step.key}
            title={chip.title}
            style={{
              fontSize: 12,
              padding: "2px 8px",
              borderRadius: 12,
              border: "1px solid var(--border, #ddd)",
              color: chip.color,
              // A long reason wraps inside its card; unbroken it stretched the
              // whole page past the phone's edge.
              maxWidth: "100%",
              overflowWrap: "anywhere",
            }}
          >
            <strong style={{ color: "var(--text, inherit)" }}>
              {STEP_ICONS[step.key] ?? ""} {step.label}
            </strong>{" "}
            {chip.text}
          </span>
        );
      })}
    </div>
  );
}

export default function OneButtonPanel({ onComplete }: { onComplete: () => void }) {
  const [run, setRun] = useState<OrchestratorStatus | null>(null);
  const [ready, setReady] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Whether the server can read the plan meters (the sweep's usage guard),
  // and the saved switch that pauses the sweep when it can't. Read only
  // with AI on: the status call starts the CLI on the server (cached there).
  const [meters, setMeters] = useState<ClaudeStatus | null>(null);
  const [pauseUnreadable, setPauseUnreadable] = useState(false);
  const wasRunning = useRef(false);
  const onCompleteRef = useRef(onComplete);
  onCompleteRef.current = onComplete;

  useEffect(() => {
    let alive = true;
    // Re-attach to a run already in flight (it survives page changes).
    api.orchestratorStatus().then((s) => alive && setRun(s)).catch(() => {});
    api
      .settings()
      .then((s) => {
        if (!alive) return;
        setReady(s.news_web_enabled && s.llm_enabled);
        setPauseUnreadable(s.claude_guard_pause_unreadable);
        if (s.llm_enabled) {
          api
            .claudeStatus()
            .then((c) => alive && setMeters(c))
            .catch(() => {}); // best-effort: no notice without an answer
        }
      })
      .catch(() => alive && setReady(null));
    return () => {
      alive = false;
    };
  }, []);

  // Poll while running; refresh the dashboard once on the running -> done edge.
  useEffect(() => {
    if (!run?.running) {
      if (wasRunning.current) {
        wasRunning.current = false;
        setStopping(false);
        onCompleteRef.current();
      }
      return;
    }
    wasRunning.current = true;
    const id = setInterval(async () => {
      try {
        setRun(await api.orchestratorStatus());
      } catch {
        /* transient — keep the last snapshot */
      }
    }, POLL_MS);
    return () => clearInterval(id);
  }, [run?.running]);

  async function start() {
    setBusy(true);
    setStopping(false);
    setError(null);
    try {
      setRun(await api.runOrchestrator());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    setStopping(true); // lands only after the current step (can take minutes)
    try {
      setRun(await api.stopOrchestrator());
    } catch (e) {
      setStopping(false);
      setError((e as Error).message);
    }
  }

  const running = run?.running ?? false;
  // A stop can take minutes to land; the snapshot's stop_requested (optional —
  // older backends omit it) survives a page reload, unlike the local click state.
  const stopPending = stopping || (run?.stop_requested ?? false);
  const badge = run ? RUN_STATE_BADGE[run.state] : undefined;
  const settled =
    run?.steps.filter((s) => s.status !== "pending" && s.status !== "running").length ?? 0;
  // Skips are savings, not work done — a run that skipped four lenses read
  // "6/6 steps" over "4 of 6 ran". Counted the backend's way: a failed step
  // still ran.
  const tally = (status: string) => run?.steps.filter((s) => s.status === status).length ?? 0;
  const skipped = tally("skipped");
  const failed = tally("error");
  const ran = settled - skipped;
  const currentLabel = run?.steps.find((s) => s.key === run.current_step)?.label;
  // The collapsed header's status line (2026-09-09 review F6): the last
  // run's outcome in a few words, where a bare button used to be.
  const last = !running && run?.state === "idle" ? run.last_run : null;
  const lastTally = (status: string) => last?.steps.filter((s) => s.status === status).length ?? 0;
  const lastSkipped = lastTally("skipped");
  const lastRan =
    (last?.steps.filter((s) => s.status !== "pending" && s.status !== "running").length ?? 0) -
    lastSkipped;
  // The guard can't see the plan: open the panel so the notice is not
  // folded away behind the header.
  const metersWarning = metersNotice(meters, pauseUnreadable) != null;

  const controls = running ? (
    <button
      type="button"
      className="danger"
      disabled={stopPending}
      title={
        stopPending
          ? "Stop already requested — the run ends after the in-flight step finishes"
          : "Stops after the current step finishes — an in-flight step can take minutes to land"
      }
      onClick={stop}
    >
      {stopPending ? "Stopping…" : "■ Stop"}
    </button>
  ) : (
    <button
      type="button"
      disabled={busy || ready === false}
      title={
        ready === false
          ? "Turn on News web search and AI (Claude Code) in Settings first"
          : "Sweep news, write the daily brief, research candidates and write the advisor reports (lenses with nothing material are skipped)"
      }
      onClick={start}
    >
      {busy ? "Starting…" : "▶ Run everything"}
    </button>
  );

  return (
    // Collapsed (the default) shows just the header: name and Run —
    // the controls stay live in the summary. Starting (or re-attaching to)
    // a run auto-expands so the steps are visible.
    <CollapsePanel
      title={
        <>
          ⚡ One Button
          {last && (
            <span className="collapse-sub">
              <span className="hide-sm">· </span>last run {fmtWhen(last.finished_at)} · {lastRan} ran · {lastSkipped} skipped
            </span>
          )}
        </>
      }
      actions={controls}
      className="one-button"
      openWhen={running || metersWarning}
      style={{ marginBottom: 16 }}
    >
      <PlanMetersNotice status={meters} pauseWhenUnreadable={pauseUnreadable} />
      <div className="muted" style={{ fontSize: 12 }}>
        News sweep → daily brief → discovery (weekly) → the three advisor lenses, in
        order; a step with nothing new is skipped with its reason.
      </div>
      <Hint>
          Skips are savings, not failures: the brief while today's is under 4h old,
          discovery within a week of a scan (the Advisor page's Scan button runs it any
          time), and a lens re-pressed the same market day with nothing new since its
          report — a new trading day always runs the lenses; a weekend after Friday's
          report skips them unless a trade, a dispute, a note, a sentiment flip or a big
          move happened. A quiet lens still says what stands ("open: MRK exit (2 sessions
          left) …"). It runs on your Claude plan with up to 8 tickers in flight, and the
          news sweep pauses at the plan-usage thresholds set in Settings. A failed step is
          recorded and skipped over, not fatal. It's slow and keeps running even if you
          leave the page.
      </Hint>

      {error && <ErrorNote message={error} />}

      {run && run.state !== "idle" && (
        <div style={{ marginTop: 10 }}>
          <div style={{ fontSize: 13 }}>
            {badge && <span style={{ color: badge.color, fontWeight: 600 }}>{badge.text}</span>}{" "}
            <span className="muted">
              {ran} ran · {skipped} skipped
              {failed ? ` · ${failed} failed` : ""}
              {run.workers > 1 ? ` · ${run.workers}×` : ""}
              {running && currentLabel ? ` · on ${currentLabel}` : ""}
              {run.started_at
                ? running
                  ? ` · running ${fmtElapsed(run.started_at, null)}`
                  : ` · took ${fmtElapsed(run.started_at, run.finished_at)}`
                : ""}
            </span>
          </div>
          {run.message && (
            <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
              {run.message}
            </div>
          )}
          <div className="bar-track" style={{ marginTop: 8 }}>
            <div
              className="bar-fill"
              style={{ width: `${(settled / run.steps.length) * 100}%` }}
            />
          </div>
          <StepChips steps={run.steps} run={run} />
        </div>
      )}

      {run && run.state === "idle" && run.last_run && (
        <div style={{ marginTop: 10 }}>
          <div style={{ fontSize: 13 }}>
            <span className="muted">Last run</span>{" "}
            {RUN_STATE_BADGE[run.last_run.state] && (
              <span
                style={{
                  color: RUN_STATE_BADGE[run.last_run.state].color,
                  fontWeight: 600,
                }}
              >
                {RUN_STATE_BADGE[run.last_run.state].text}
              </span>
            )}{" "}
            <span className="muted">
              · finished {fmtWhen(run.last_run.finished_at)}
              {run.last_run.started_at
                ? ` · took ${fmtElapsed(run.last_run.started_at, run.last_run.finished_at)}`
                : ""}
              {run.last_run.workers > 1 ? ` · ${run.last_run.workers}×` : ""}
            </span>
          </div>
          {run.last_run.message && (
            <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
              {run.last_run.message}
            </div>
          )}
          <StepChips steps={run.last_run.steps} run={run} />
        </div>
      )}
    </CollapsePanel>
  );
}
