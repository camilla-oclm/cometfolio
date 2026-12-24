import { useState } from "react";
import { api, DailyBriefResponse } from "../api/client";
import MarkdownLite from "./MarkdownLite";
import { ErrorNote } from "./ui";
import { fmtTime, isWeekendLocal, parseServerDate, todayLocalISO } from "../format";
import { fmtDay } from "./CallRegistry";

/** The Dashboard's morning digest: the broad tape + owned sectors, written by
 * the LLM from stored material — deliberately not ticker-by-ticker. One brief
 * per day; the One Button writes it after the sweep (and skips only while
 * today's is under 4h old — an older one is rewritten in place), the button
 * here always regenerates. Since 2026-09-09 (mobile review F6) the text is
 * the visible thing — clamped to a few lines until "Read more" — and the
 * rewrite is a small header action; it used to hide behind a collapsed
 * panel whose only visible content was the button. */
export default function DailyBriefCard({
  data,
  error,
  onReload,
}: {
  data: DailyBriefResponse | null;
  error: string | null;
  onReload: () => void;
}) {
  const [generating, setGenerating] = useState(false);
  const [genError, setGenError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);

  const brief = data?.brief ?? null;
  const ready = data != null && data.llm_enabled && data.llm_ready;
  const today = todayLocalISO();
  const stale = brief != null && brief.date !== today;
  // On a weekend Friday's brief IS the latest tape — no nudge to write one
  // for a day the markets never opened (the button stays for a rewrite).
  const weekend = isWeekendLocal();

  async function generate() {
    setGenerating(true);
    setGenError(null);
    try {
      await api.generateDailyBrief();
      setExpanded(true);
      onReload();
    } catch (err) {
      setGenError((err as Error).message);
    } finally {
      setGenerating(false);
    }
  }

  return (
    <div className="panel" style={{ marginBottom: 16 }}>
      <div className="row-split">
        <h3>🗞️ Daily brief</h3>
        <button
          type="button"
          className="ghost"
          disabled={generating || !ready}
          title={
            ready
              ? "Write today's brief from the stored market news and your sectors (one small LLM call; replaces today's if it exists)"
              : "Turn on AI (Claude Code) in Settings first"
          }
          onClick={generate}
        >
          {generating ? "Writing…" : brief && !stale ? "↻ Rewrite" : "Write today's brief"}
        </button>
      </div>
      <div className="panel-sub">
        {brief ? (
          <>
            {stale ? "Latest is from " : "Written "}
            {fmtDay(brief.date)}, {fmtTime(parseServerDate(brief.created_at))} · {brief.model}
          </>
        ) : (
          "The broad tape and your sectors, in one read — no ticker lists. Runs with the One Button, or on demand here."
        )}
      </div>
      {genError && <ErrorNote message={genError} />}
      {error && !genError && <ErrorNote message={error} />}
      {brief && (
        <div style={{ opacity: stale ? 0.75 : 1 }}>
          {stale &&
            (weekend ? (
              <div className="muted" style={{ marginBottom: 8, fontSize: 12 }}>
                Markets are closed — the latest brief is from {fmtDay(brief.date)}.
              </div>
            ) : (
              <div className="warn-note" style={{ marginBottom: 8, fontSize: 12 }}>
                This brief is from {fmtDay(brief.date)} — run the One Button or write a fresh
                one for today.
              </div>
            ))}
          <div className={"brief-body" + (expanded ? "" : " clamped")}>
            <MarkdownLite text={brief.content} />
          </div>
          <button
            type="button"
            className="linklike"
            style={{ fontSize: 12, marginTop: 6 }}
            onClick={() => setExpanded((v) => !v)}
          >
            {expanded ? "Show less ▴" : "Read more ▾"}
          </button>
        </div>
      )}
    </div>
  );
}
