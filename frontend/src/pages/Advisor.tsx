import { ReactNode, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Link, useSearchParams } from "react-router";
import {
  api,
  AdvisorReportRow,
  CallDiff,
  Candidate,
  CandidateQuote,
  DiscoveryRunResult,
  DismissReason,
  ExtractStatus,
} from "../api/client";
import PhoneFold from "../components/PhoneFold";
import { useFetch, useReloadOn } from "../hooks/useFetch";
import { safeHref } from "../safeHref";
import MarkdownLite from "../components/MarkdownLite";
import {
  TodayPanel,
  TodayTable,
  accountabilityTiles,
  disputesLine,
  fmtDay,
  sampleCaveat,
} from "../components/CallRegistry";
import InvestorNotesPanel from "../components/InvestorNotes";
import WeeklyRecap from "../components/WeeklyRecap";
import {
  CandidateResearch,
  createResearchStore,
  ResearchState,
} from "../components/DiscoveryResearch";
import { EmptyState, ErrorNote, Hint, Pct, Spinner, StatCard, PageHead } from "../components/ui";
import { fmtCompact, fmtDayStamp, fmtNum, fmtPct1, fmtStamp, parseServerDate, sessionLabel } from "../format";

// One-tap dismissal reasons: all but "Not now" teach future scans what to
// steer away from (the backend feeds them into scan planning).
const DISMISS_LABELS: Record<DismissReason, string> = {
  cant_buy: "Can't buy",
  weak_thesis: "Weak thesis",
  duplicate_theme: "Own the theme",
  not_now: "Not now",
};

const KIND_LABELS: Record<string, string> = {
  review: "CIO review",
  moves: "Moves",
  journal: "Journal",
};
const KIND_ORDER = ["review", "moves", "journal"];

// Verb shown on the button while that lens is running.
const KIND_BUSY: Record<string, string> = {
  review: "Reviewing…",
  moves: "Weighing moves…",
  journal: "Writing…",
};

// Hover hint per lens when the integration is ready.
const KIND_HINTS: Record<string, string> = {
  review:
    "A candid CIO review plus a pre-mortem: what drives the portfolio, hidden overlaps, and the most likely ways it gets badly hurt — focused on what changed since its last run",
  moves:
    "One capital-allocation report: ranks reductions (trim/exit) of your holdings and entries from your watchlist, with sales funding buys — it only ever suggests names you hold or watch; discovery candidates join in once you promote them below",
  journal:
    "A quarterly letter to yourself — the period's performance, decisions and news — plus a conduct audit citing your own trades",
};

function fmtDateTime(s: string): string {
  return fmtStamp(s);
}

// Pull the guaranteed "## Bottom line" section out so it can headline the
// report; the remaining body keeps its natural order.
function splitBottomLine(content: string): { bottomLine: string | null; body: string } {
  const m = content.match(/^#{1,4}\s*bottom line\s*$/im);
  if (!m || m.index === undefined) return { bottomLine: null, body: content };
  const after = content.slice(m.index + m[0].length);
  const next = after.search(/\n#{1,4}\s+/);
  const bottomLine = (next === -1 ? after : after.slice(0, next)).trim();
  const body = (content.slice(0, m.index) + (next === -1 ? "" : after.slice(next))).trim();
  return { bottomLine: bottomLine || null, body };
}

// "Data the model saw", fetched only when expanded — the digest can be 100k+
// chars per report, so the list endpoint no longer ships it.
const contentCache = new Map<number, string>();

function DigestDetails({ reportId }: { reportId: number }) {
  const [digest, setDigest] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function load() {
    if (digest != null || loading) return;
    setLoading(true);
    setError(null); // closing and reopening retries a failed fetch
    try {
      const r = await api.advisorReport(reportId);
      setDigest(r.digest);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setLoading(false);
    }
  }

  return (
    <details
      style={{ marginTop: 10 }}
      onToggle={(e) => {
        if (e.currentTarget.open) void load();
      }}
    >
      <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
        Data the model saw
      </summary>
      {loading ? (
        <Spinner label="Loading digest…" />
      ) : error ? (
        <ErrorNote message={error} />
      ) : digest != null ? (
        <pre className="advisor-digest">{digest}</pre>
      ) : null}
    </details>
  );
}

const CHANGE_LABEL: Record<string, string> = {
  added: "new",
  changed: "changed",
  stood_down: "stood down",
  dropped: "dropped",
  reversed: "reversed",
};

/** What this report's bottom line changed against the previous Moves —
 * machine-made from the parsed lines (2026-09-06 review, U3/M2), so a
 * level or window that moved overnight is said out loud. */
function CallDiffBlock({ diff }: { diff: CallDiff }) {
  return (
    <div className="call-diff">
      <div
        className="label"
        title="Compared by ticker from the two parsed bottom lines — the tracker's own reading, not the model's account of itself"
      >
        Since the previous Moves · {fmtDateTime(diff.prev_created_at)}
      </div>
      {diff.items.length === 0 ? (
        <div>
          No change to the calls
          {diff.unchanged > 0 &&
            ` — ${diff.unchanged} restated as ${diff.unchanged === 1 ? "it was" : "they were"}`}
          .
        </div>
      ) : (
        <ul>
          {diff.items.map((i) => (
            <li key={`${i.ticker}-${i.change}`}>
              <b>{i.ticker}</b>{" "}
              <span className={`diff-tag ${i.change}`}>{CHANGE_LABEL[i.change] ?? i.change}</span>
              {i.change === "added"
                ? `${i.action}${i.note !== "new" ? ` (${i.note})` : ""}`
                : i.change === "dropped"
                  ? `${i.action} — ${i.note}`
                  : i.note}
            </li>
          ))}
          {diff.unchanged > 0 && (
            <li className="muted">
              {diff.unchanged} unchanged
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

/** The history picker's one-line changelog per report, kept short. */
function pickerSummary(diff: CallDiff | null): string {
  if (!diff) return "";
  const text = diff.summary.length > 70 ? diff.summary.slice(0, 69).trimEnd() + "…" : diff.summary;
  return ` — ${text}`;
}

function ReportView({
  report,
  picker,
  onDelete,
}: {
  report: AdvisorReportRow;
  /** The list of this lens's reports; it names the date, so the line does not. */
  picker?: ReactNode;
  onDelete: () => void;
}) {
  // The list carries content only for the newest report per lens; an older
  // one loads on demand (and is cached for the session).
  const [content, setContent] = useState<string | null>(report.content);
  const [loadError, setLoadError] = useState<string | null>(null);
  useEffect(() => {
    setContent(report.content ?? contentCache.get(report.id) ?? null);
    setLoadError(null);
    if (report.content != null || contentCache.has(report.id)) return;
    let cancelled = false;
    api
      .advisorReport(report.id)
      .then((r) => {
        contentCache.set(report.id, r.content);
        if (!cancelled) setContent(r.content);
      })
      .catch((err) => {
        if (!cancelled) setLoadError((err as Error).message);
      });
    return () => {
      cancelled = true;
    };
  }, [report.id, report.content]);
  const { bottomLine, body } = splitBottomLine(content ?? "");
  const [copied, setCopied] = useState(false);
  // The report opens on its bottom line and the call diff; the rest of the
  // prose unfolds on request (a phone since 2026-09-09, review F24; every
  // width since 2026-12-24).
  const [full, setFull] = useState(false);
  useEffect(() => setFull(false), [report.id]);

  function copy() {
    navigator.clipboard?.writeText(content ?? "").then(
      () => {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      },
      () => {}
    );
  }

  return (
    <>
      {loadError && <ErrorNote message={`Could not load this report: ${loadError}`} />}
      {content == null && !loadError && <div className="muted">Loading report…</div>}
      <div className="row-split">
        <div>
          <div className="muted report-line" style={{ fontSize: 12 }}>
            {picker ?? (
              <span title="The session this report's closes belong to — the price store never holds the current day's bar, so a weekend or Monday report reads Friday's closes">
                {fmtDateTime(report.created_at)} · {sessionLabel(report.created_at)}
              </span>
            )}
            <span>
              {report.model}
              {report.digest_as_of ? ` · snapshot as of ${report.digest_as_of}` : ""}
            </span>
          </div>
          {report.digest_snapshot && (
            <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
              {report.digest_snapshot}
            </div>
          )}
        </div>
        <div style={{ display: "flex", gap: 6 }}>
          <button type="button" className="ghost" onClick={copy} title="Copy this report as markdown">
            {copied ? "Copied" : "Copy"}
          </button>
          <button
            type="button"
            className="ghost"
            onClick={onDelete}
            title="Delete this report (asks first)"
          >
            Delete
          </button>
        </div>
      </div>
      {report.digest_unpriced && (
        <div style={{ fontSize: 12, marginTop: 4, color: "var(--st-warn)" }}>
          No live price for {report.digest_unpriced} — excluded from the figures
          the model saw.
        </div>
      )}
      {report.diff && <CallDiffBlock diff={report.diff} />}
      {bottomLine && (
        <div className="advisor-bottomline">
          <div className="label">Bottom line</div>
          {/* One call (or verdict) per line is the section's contract —
              soft-wrapping them into one paragraph made a wall. */}
          <MarkdownLite text={bottomLine} breakLines />
        </div>
      )}
      <div className={"report-rest" + (full ? " open" : "")}>
        <MarkdownLite text={body} />
        <DigestDetails key={report.id} reportId={report.id} />
      </div>
      {body && (
        <button
          type="button"
          className="linklike report-toggle"
          onClick={() => setFull((v) => !v)}
        >
          {full ? "Hide the full report" : "Read the full report"}
        </button>
      )}
    </>
  );
}

/** Where a price sits in its 52-week range, 0–100; null when unknowable. */
function rangePos(price: number | null, low: number | null, high: number | null) {
  if (price == null || low == null || high == null || high <= low) return null;
  return Math.max(0, Math.min(100, ((price - low) / (high - low)) * 100));
}

// Comfortable touch target for the row actions (they're tapped on a phone
// while triaging dozens of names — default button padding is too fiddly).
const TAP = { minHeight: 40, padding: "8px 14px" } as const;

function CandidateRow({
  candidate,
  quote,
  busy,
  onResolve,
  research,
  onOpenResearch,
  onRetryResearch,
}: {
  candidate: Candidate;
  quote?: CandidateQuote;
  busy: boolean;
  onResolve: (id: number, action: "promote" | "dismiss", reason?: DismissReason) => void;
  research: ResearchState | undefined;
  onOpenResearch: () => void;
  onRetryResearch: () => void;
}) {
  const c = candidate;
  // Dismiss is two taps: the second offers the why (the reason feeds future
  // scan planning), or "just dismiss" for no reason at all.
  const [choosingReason, setChoosingReason] = useState(false);
  const price = quote?.live_price ?? c.last_price;
  const pos = rangePos(price, c.week52_low, c.week52_high);
  const facts = [
    c.market_cap != null ? `mcap ${fmtCompact(c.market_cap, c.currency)}` : null,
    c.pe_ratio != null ? `P/E ${fmtNum(c.pe_ratio, 1)}` : null,
    c.dividend_yield_pct != null ? `yield ${fmtPct1(c.dividend_yield_pct)}` : null,
    pos != null ? `${fmtPct1(pos)} of 52w range` : null,
  ].filter(Boolean);
  return (
    <div style={{ padding: "10px 0", borderTop: "1px solid var(--border, #333)" }}>
      <div className="row-split">
        <div>
          <strong>{c.ticker}</strong>{" "}
          {c.name && <span className="muted">{c.name}</span>}{" "}
          <span className="badge">{c.source === "gap" ? "gap" : "chain"}</span>
        </div>
        {price != null && (
          <span className="muted" style={{ fontSize: 12 }}>
            {fmtNum(price)} {c.currency}
            {quote?.since_discovery_pct != null ? (
              <>
                {" · "}
                <Pct value={quote.since_discovery_pct} /> since found
              </>
            ) : (
              " at discovery"
            )}
          </span>
        )}
      </div>
      {c.thesis && <div style={{ fontSize: 13, marginTop: 4 }}>{c.thesis}</div>}
      {facts.length > 0 && (
        <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
          {facts.join(" · ")}
        </div>
      )}
      <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
        {c.source === "gap" ? "Gap: " : "Chain: "}
        {c.theme || "—"}
        {c.evidence_url && (
          <>
            {" · "}
            <a href={safeHref(c.evidence_url)} target="_blank" rel="noreferrer">
              {c.evidence_title || "source"} ↗
            </a>
          </>
        )}
      </div>
      <CandidateResearch
        candidate={c}
        state={research}
        onOpen={onOpenResearch}
        onRetry={onRetryResearch}
      />
      {choosingReason ? (
        <div style={{ display: "flex", gap: 8, marginTop: 8, flexWrap: "wrap", alignItems: "center" }}>
          <span className="muted" style={{ fontSize: 12 }}>Why?</span>
          {(Object.keys(DISMISS_LABELS) as DismissReason[]).map((r) => (
            <button
              key={r}
              type="button"
              style={TAP}
              disabled={busy}
              title={
                r === "not_now"
                  ? "Timing only — future scans don't learn from this"
                  : "Future scans will steer away from this pattern"
              }
              onClick={() => onResolve(c.id, "dismiss", r)}
            >
              {DISMISS_LABELS[r]}
            </button>
          ))}
          <button
            type="button"
            className="danger"
            style={TAP}
            disabled={busy}
            title="Dismiss without a reason"
            onClick={() => onResolve(c.id, "dismiss")}
          >
            Just dismiss
          </button>
          <button
            type="button"
            className="ghost"
            style={TAP}
            onClick={() => setChoosingReason(false)}
          >
            Cancel
          </button>
        </div>
      ) : (
        <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
          <button
            type="button"
            style={TAP}
            disabled={busy}
            title="Add to the watchlist (the thesis becomes its note) and let the Moves lens take over"
            onClick={() => onResolve(c.id, "promote")}
          >
            {busy ? "Saving…" : "Add to watchlist"}
          </button>
          <button
            type="button"
            className="danger"
            style={TAP}
            disabled={busy}
            title="Dismissals are remembered — this name will never be re-pitched"
            onClick={() => setChoosingReason(true)}
          >
            Dismiss
          </button>
        </div>
      )}
    </div>
  );
}

function DiscoveryPanel() {
  const discovery = useFetch(() => api.discovery(), []);
  const [running, setRunning] = useState(false);
  const [runResult, setRunResult] = useState<DiscoveryRunResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<number | null>(null);
  // Resolves are optimistic: the POST already returns the updated row, so it
  // overlays the fetched pool instead of refetching everything — a tap must
  // not cost a network round-trip beyond its own POST.
  const [overrides, setOverrides] = useState<Record<number, Candidate>>({});
  // Live prices arrive separately (the pool GET is instant, the quote batch
  // for a big pool takes seconds) and fill in whenever they land.
  const [quotes, setQuotes] = useState<Record<number, CandidateQuote>>({});
  // The research write-ups stay out of the pool GET (most of its weight):
  // each loads once, when its card's "Why" is first opened, and is kept
  // while the page stays open.
  const research = useMemo(() => createResearchStore(), []);
  useSyncExternalStore(research.subscribe, research.getVersion);

  useEffect(() => {
    // Fresh pool from the server: drop stale overlays, refresh quotes.
    setOverrides({});
    const hasPending = (discovery.data?.candidates ?? []).some(
      (c) => c.status === "new"
    );
    if (!hasPending) {
      setQuotes({});
      return;
    }
    let stale = false;
    api
      .discoveryQuotes()
      .then((r) => {
        if (!stale) {
          setQuotes(Object.fromEntries(r.quotes.map((q) => [q.id, q])));
        }
      })
      .catch(() => {}); // best-effort: rows fall back to the discovery price
    return () => {
      stale = true;
    };
  }, [discovery.data]);

  async function runScan() {
    setRunning(true);
    setError(null);
    setRunResult(null);
    try {
      const res = await api.runDiscovery();
      setRunResult(res);
      discovery.reload();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setRunning(false);
    }
  }

  async function resolve(id: number, action: "promote" | "dismiss", reason?: DismissReason) {
    setBusyId(id);
    setError(null);
    try {
      const updated =
        action === "promote"
          ? await api.promoteCandidate(id)
          : await api.dismissCandidate(id, reason);
      setOverrides((o) => ({ ...o, [id]: updated }));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusyId(null);
    }
  }

  const d = discovery.data;
  const ready = d != null && d.web_enabled && d.llm_enabled && d.llm_ready;
  const candidates = (d?.candidates ?? []).map((c) => overrides[c.id] ?? c);
  const pending = candidates.filter((c) => c.status === "new");
  const resolved = candidates.filter((c) => c.status !== "new");

  // Group the pending pool by sector so it reads as a compact index instead of
  // one ever-growing list; biggest sectors first.
  const bySector = new Map<string, Candidate[]>();
  for (const c of pending) {
    const key = c.sector || "Other";
    const arr = bySector.get(key);
    if (arr) arr.push(c);
    else bySector.set(key, [c]);
  }
  const sectorGroups = [...bySector.entries()].sort(
    (a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0])
  );

  return (
    <PhoneFold
      keep="advisor.discovery"
      title="Discovery"
      note={d ? (pending.length > 0 ? `${pending.length} to review` : "none waiting") : undefined}
      open={running}
    >
      <div className="row-split">
        <div>
          <Hint>
            Machine-source a few deeply researched tickers from your portfolio's gaps and the
            market narrative's consequences — each finalist is quote-validated, then researched
            (follow-up searches, page reads) into a written case: chain, numbers, bear case.
            Promote the keepers to the watchlist; the Moves lens ranks them from there. Runs
            weekly in the One Button; the button here runs it any time.
          </Hint>
        </div>
        <button
          type="button"
          disabled={running || !ready}
          title={
            ready
              ? "Plan queries from your gap profile + market news, search, shortlist ~3 names, then deep-research each into a written rationale"
              : "Turn on News web search and AI (Claude Code) in Settings first"
          }
          onClick={runScan}
        >
          {running ? "Scanning…" : "Scan for candidates"}
        </button>
      </div>
      {running && (
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          Planning, searching, then deep-researching ~3 finalists (follow-up
          searches + page reads each) — this can take a few minutes.
        </div>
      )}
      {runResult && (
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          Scan done: {runResult.queries} queries → {runResult.proposed} proposed,{" "}
          {runResult.skipped_known} already known, {runResult.shortlisted}{" "}
          shortlisted, {runResult.dropped_invalid} failed quote validation,{" "}
          <strong>
            {runResult.added} added ({runResult.researched} researched)
          </strong>
          .
        </div>
      )}
      {error && <ErrorNote message={error} />}
      {discovery.error && !error && <ErrorNote message={discovery.error} />}

      {pending.length > 0 ? (
        <div style={{ marginTop: 10 }}>
          <div className="muted" style={{ fontSize: 12, marginBottom: 2 }}>
            {pending.length} pending across {sectorGroups.length} sector
            {sectorGroups.length === 1 ? "" : "s"} — expand a sector to review
          </div>
          {sectorGroups.map(([sector, cands]) => (
            <details key={sector} style={{ marginTop: 4 }}>
              <summary style={{ cursor: "pointer", padding: "6px 0" }}>
                <strong>{sector}</strong>{" "}
                <span className="muted" style={{ fontSize: 12 }}>
                  · {cands.length}
                </span>
              </summary>
              <div style={{ paddingLeft: 8 }}>
                {cands.map((c) => (
                  <CandidateRow
                    key={c.id}
                    candidate={c}
                    quote={quotes[c.id]}
                    busy={busyId === c.id}
                    onResolve={resolve}
                    research={research.get(c.id)}
                    onOpenResearch={() => research.open(c.id)}
                    onRetryResearch={() => research.open(c.id, true)}
                  />
                ))}
              </div>
            </details>
          ))}
        </div>
      ) : (
        d != null && (
          <div className="muted" style={{ fontSize: 13, marginTop: 10 }}>
            No pending candidates{candidates.length > 0 ? " — all resolved" : ""}.
            Run a scan to source new ones.
          </div>
        )
      )}

      {resolved.length > 0 && (
        <details style={{ marginTop: 10 }}>
          <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
            Resolved ({resolved.length})
          </summary>
          <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
            {resolved.map((c) => (
              <div key={c.id}>
                {c.ticker} — {c.status === "promoted" ? "promoted" : "dismissed"}
                {c.dismiss_reason ? ` · ${DISMISS_LABELS[c.dismiss_reason].toLowerCase()}` : ""}
                {c.resolved_at ? ` (${fmtDayStamp(c.resolved_at)})` : ""}
              </div>
            ))}
          </div>
        </details>
      )}
    </PhoneFold>
  );
}

/** Reads `read` after `ms`, and again after each failure (a phone that lost
 * the network must not leave "Extracting…" frozen). The first answer ends it:
 * the caller's next render decides whether to ask again. Returns the stop. */
function pollAfter<T>(read: () => Promise<T>, onAnswer: (v: T) => void, ms: number): () => void {
  let stopped = false;
  let timer = 0;
  const ask = () => {
    timer = window.setTimeout(() => {
      read().then(
        (v) => !stopped && onAnswer(v),
        () => !stopped && ask(),
      );
    }, ms);
  };
  ask();
  return () => {
    stopped = true;
    window.clearTimeout(timer);
  };
}

// ---------- Scorecard: the adviser's track record ----------

export function ScorecardPanel({ version = 0, onChanged }: { version?: number; onChanged?: () => void }) {
  const sc = useFetch(() => api.scorecard(), []);
  useReloadOn(version, sc.reload);
  // A Placed / Filled / Declined / Reconsider write: refetch here and let
  // the page bump the Today panel above (same rows, other fetch).
  const changed = () => {
    sc.reload();
    onChanged?.();
  };
  const [extract, setExtract] = useState<ExtractStatus | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const wasRunning = useRef(false);
  // The shadow book (WP6): with advice vs without, one line under the tiles.
  const shadow = useFetch(() => api.shadowBook(), []);
  useReloadOn(version, shadow.reload);

  // Re-attach on mount: the extraction is a server-side job, so a reopened
  // page (or a phone coming back) just resumes watching what's in flight.
  useEffect(() => {
    api.extractStatus().then(setExtract).catch(() => {});
  }, []);

  // While it runs, poll every 2s; on the running -> finished edge, pull the
  // freshly extracted calls into the scorecard.
  useEffect(() => {
    if (extract?.running) {
      wasRunning.current = true;
      return pollAfter(() => api.extractStatus(), setExtract, 2000);
    }
    if (wasRunning.current) {
      wasRunning.current = false;
      sc.reload();
    }
  }, [extract, sc.reload]);

  async function startExtract() {
    setActionError(null);
    try {
      setExtract(await api.extractCalls());
    } catch (err) {
      setActionError((err as Error).message);
    }
  }

  async function stopExtract() {
    try {
      setExtract(await api.stopExtract());
    } catch (err) {
      setActionError((err as Error).message);
    }
  }

  const data = sc.data;
  const calls = data?.calls ?? [];
  // Open calls most urgent first (act-by day, then ticker) — the same rows
  // in the same order as the Today table above; each expands into its
  // full record.
  const open = calls
    .filter((c) => c.status === "open")
    .sort(
      (a, b) =>
        (a.act_by ?? "9999").localeCompare(b.act_by ?? "9999") ||
        a.ticker.localeCompare(b.ticker)
    );
  const resolved = calls.filter((c) => c.status !== "open");
  const o = data?.overall ?? null;
  const running = extract?.running ?? false;
  const remaining = running
    ? extract?.remaining_unextracted ?? 0
    : data?.remaining_unextracted ?? 0;

  return (
    <PhoneFold
      keep="advisor.scorecard"
      title="Scorecard"
      note={
        running
          ? "extracting"
          : remaining > 0
            ? `${remaining} report${remaining === 1 ? "" : "s"} to extract`
            : o
              ? `${o.hit_rate == null ? "" : `${fmtPct1(o.hit_rate)} hit rate · `}${o.open_calls} open`
              : undefined
      }
      open={running}
    >
      <div className="row-split">
        <div>
          <Hint>
            The adviser's track record: every bottom-line commitment (buy / trim / exit) held
            against your trades and the prices since. A repeated call folds into one standing
            row (affirmations counted per day); an explicit hold — or a watch on a buy proposal
            — stands the ticker's standing call down instead of scoring. A call anchored to a
            stated price level is excused from the ignored bucket if the market never offered that
            level. Returns run from the last close before each call to the newest stored close;
            every row states its own basis.
          </Hint>
        </div>
        {running ? (
          <button
            type="button"
            className="danger"
            onClick={stopExtract}
            title="Stop after the report being extracted now — progress is kept"
          >
            Stop
          </button>
        ) : remaining > 0 ? (
          <button
            type="button"
            onClick={startExtract}
            title="Extract calls from the stored reports not yet processed — runs server-side (safe to close the page), one small LLM call per report"
          >
            Extract {remaining} report{remaining === 1 ? "" : "s"}
          </button>
        ) : null}
      </div>

      {running && extract && (
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          Extracting… {extract.done}/{extract.total}
          {extract.new_calls > 0 &&
            ` · ${extract.new_calls} new call${extract.new_calls === 1 ? "" : "s"}`}
          {extract.stop_requested && " · stopping after this report"}
        </div>
      )}
      {!running && extract?.message && remaining > 0 && (
        <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
          {extract.message}
        </div>
      )}
      {actionError && <ErrorNote message={actionError} />}
      {sc.error && <ErrorNote message={sc.error} />}

      {o && (
        <div className="grid stat-cards mt">
          {/* The accountability pair first (2026-09-06 review, U4): what
              acting on the advice has been worth, and what not acting has
              cost so far — both per call, both dated. */}
          {accountabilityTiles(o).map((t) => (
            <StatCard
              key={t.label}
              label={t.label}
              value={t.value}
              sub={t.sub}
              valueColor={t.color}
              title={t.hint}
            />
          ))}
          <StatCard
            label="Hit rate"
            value={o.hit_rate == null ? "—" : fmtPct1(o.hit_rate)}
            sub={`${o.hits} of ${o.scored} scored`}
          />
          <StatCard
            label={`Beat ${o.benchmark || "benchmark"}`}
            value={o.hit_rate_excess == null ? "—" : fmtPct1(o.hit_rate_excess)}
            sub={
              o.hit_rate_excess == null
                ? "no benchmark closes yet"
                : `${o.hits_excess} of ${o.scored_excess} beat holding it`
            }
          />
          <StatCard
            label="Open calls"
            value={String(o.open_calls)}
            sub={`${o.calls} all-time`}
          />
        </div>
      )}
      {o?.as_of && (
        <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
          As of the {fmtDay(o.as_of)} close.
          {sampleCaveat(o) && ` ${sampleCaveat(o)}`}
        </div>
      )}
      {o && shadow.data && shadow.data.calls > 0 && (
        <div
          className="muted"
          style={{ fontSize: 12, marginTop: 4 }}
          title="The shadow book: your trade log plus one synthetic trade per call you did not act on, applied on the call day at the call's basis price and stated size, as a time-weighted return beside the real book's — drawn as the dashed line on the Dashboard's performance chart"
        >
          {shadow.data.summary} <Link to="/">chart →</Link>
        </div>
      )}
      {o && disputesLine(o) && (
        <div
          className="muted"
          style={{ fontSize: 12, marginTop: 4 }}
          title="Accountability both ways: the calls you disputed, how many the Moves desk answered under its '## Investor disputes' heading, and how many of those answers re-sized, stood down or withdrew the call (read from the record)"
        >
          {disputesLine(o)}
        </div>
      )}
      {o && <WeeklyRecap version={version} />}

      {calls.length > 0 ? (
        <>
          <details style={{ marginTop: 10 }}>
            <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
              Open ({open.length})
            </summary>
            {open.length === 0 ? (
              <div className="muted" style={{ fontSize: 13, padding: "6px 0" }}>
                Nothing standing — the next report with a committed bottom line
                opens the book.
              </div>
            ) : (
              <div style={{ marginTop: 6 }}>
                <TodayTable calls={open} expandable onChanged={changed} />
              </div>
            )}
          </details>
          {resolved.length > 0 && (
            <details style={{ marginTop: 10 }}>
              <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
                Resolved ({resolved.length})
              </summary>
              {/* The same table as the Open list (2026-09-14 — the two lists used
                  to read differently): the chip is what closed the call. */}
              <div style={{ marginTop: 6 }}>
                <TodayTable calls={resolved} resolved expandable onChanged={changed} />
              </div>
            </details>
          )}
          {data && data.summary.length > 0 && (
            <details style={{ marginTop: 10 }}>
              <summary className="muted" style={{ cursor: "pointer", fontSize: 12 }}>
                By lens
              </summary>
              {data.summary.map((s) => (
                <div key={s.kind} className="muted" style={{ fontSize: 12, marginTop: 4 }}>
                  {KIND_LABELS[s.kind] ?? s.kind}: {s.calls} call
                  {s.calls === 1 ? "" : "s"} · followed {fmtPct1(s.followed_pct)}
                  {s.buy_scored > 0 && (
                    <>
                      {" "}
                      · buys {s.buy_hits}/{s.buy_scored} hit
                    </>
                  )}
                  {s.sell_scored > 0 && (
                    <>
                      {" "}
                      · sells {s.sell_hits}/{s.sell_scored} hit
                    </>
                  )}
                </div>
              ))}
            </details>
          )}
        </>
      ) : data != null ? (
        <div className="muted" style={{ fontSize: 13, marginTop: 10 }}>
          {remaining > 0
            ? "No calls on record yet — extract the stored reports to build the history, or let new reports add to it as they generate."
            : "No calls on record yet — the next report with a committed bottom line starts it."}
        </div>
      ) : (
        !sc.error && <Spinner label="Loading scorecard…" />
      )}
    </PhoneFold>
  );
}

export default function Advisor() {
  const advisor = useFetch(() => api.advisor(), []);
  // Generating a report extracts its scorecard calls server-side (and a
  // delete reverts them) — bump so the panel refetches instead of showing
  // the pre-report record until the next visit.
  const [scorecardVersion, setScorecardVersion] = useState(0);
  const [generating, setGenerating] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [activeKind, setActiveKind] = useState<string | null>(null);
  const [selectedByKind, setSelectedByKind] = useState<Record<string, number>>({});
  // ?report=ID (a dispute's "report →" link, a note's acknowledgement):
  // open that lens and select that report once the list is in.
  const [params] = useSearchParams();
  const wantedReport = Number(params.get("report")) || null;
  const loadedReports = advisor.data?.reports;
  useEffect(() => {
    if (!wantedReport || !loadedReports) return;
    const r = loadedReports.find((x) => x.id === wantedReport);
    if (r) {
      setActiveKind(r.kind);
      setSelectedByKind((s) => ({ ...s, [r.kind]: r.id }));
    }
  }, [wantedReport, loadedReports]);

  async function generate(kind: string) {
    // The Journal is quarterly by design: the One Button skips it inside the
    // window; a manual press warns with the due date but never blocks.
    if (kind === "journal") {
      const last = (advisor.data?.reports ?? []).find((r) => r.kind === "journal");
      if (last) {
        const due = parseServerDate(last.created_at);
        due.setMonth(due.getMonth() + 3);
        if (new Date() < due) {
          const lastStr = fmtDayStamp(last.created_at);
          const ok = window.confirm(
            `The Journal is quarterly — the last one is from ${lastStr} and ` +
              `the next is due around ${due.toLocaleDateString(undefined, { day: "numeric", month: "short" })}.\n\nWrite one anyway?`
          );
          if (!ok) return;
        }
      }
    }
    if (kind !== "journal") {
      // Nothing changed since the lens's last report? Ask before spending a
      // report on a repeat (2026-09-06 review, M8) — the answer is the One
      // Button's own run/skip read; a failed check never blocks the press.
      const material = await api.advisorMaterial().catch(() => null);
      const lens = material?.lenses.find((l) => l.kind === kind);
      if (lens && lens.material == null) {
        const ok = window.confirm(
          `${lens.note}.\n\n${material?.weekend ? "Markets are closed — a report now is the plan for the next session. " : ""}Run the ${KIND_LABELS[kind]} anyway?`
        );
        if (!ok) return;
      }
    }
    setGenerating(kind);
    setActionError(null);
    try {
      const report = await api.generateAdvisorReport(kind);
      setActiveKind(kind); // jump to the lens we just ran
      setSelectedByKind((s) => ({ ...s, [kind]: report.id }));
      advisor.reload();
      setScorecardVersion((v) => v + 1);
    } catch (err) {
      setActionError((err as Error).message);
    } finally {
      setGenerating(null);
    }
  }

  async function deleteReport(id: number) {
    if (!window.confirm("Delete this report? This can't be undone.")) return;
    setActionError(null);
    try {
      await api.deleteAdvisorReport(id);
      advisor.reload();
      setScorecardVersion((v) => v + 1);
    } catch (err) {
      setActionError((err as Error).message);
    }
  }

  const ready = advisor.data != null;
  const effective = ready && advisor.data!.llm_enabled && advisor.data!.llm_ready;
  const reports = ready ? advisor.data!.reports : [];

  // Group by lens (the API already returns newest-first).
  const byKind: Record<string, AdvisorReportRow[]> = {};
  for (const r of reports) (byKind[r.kind] ??= []).push(r);

  const activeTab = activeKind ?? reports[0]?.kind ?? KIND_ORDER[0];
  const tabReports = byKind[activeTab] ?? [];
  const selected =
    tabReports.find((r) => r.id === selectedByKind[activeTab]) ?? tabReports[0];

  return (
    <>
      <PageHead title="Advisor" sub={<span className="hide-sm">Research input, not financial advice</span>} />

      <TodayPanel
        version={scorecardVersion}
        onChanged={() => setScorecardVersion((v) => v + 1)}
      />

      {/* Page order since 2026-09-09 (mobile review F24, decision D4):
          Today → the latest report, with the button that writes the next →
          your notes → the Scorecard → Discovery; the last three are rows
          that open (2026-12-24). */}
      {!ready ? (
        <div className="panel mt">
          {advisor.error ? (
            <ErrorNote message={advisor.error} />
          ) : (
            <Spinner label="Loading reports…" />
          )}
        </div>
      ) : (
        <div className="panel mt">
          <div className="advisor-bar">
            <div className="advisor-tabs">
              {KIND_ORDER.map((kind) => {
                const count = byKind[kind]?.length ?? 0;
                return (
                  <button
                    key={kind}
                    type="button"
                    className={"advisor-tab" + (kind === activeTab ? " active" : "")}
                    title={KIND_HINTS[kind]}
                    onClick={() => setActiveKind(kind)}
                  >
                    {KIND_LABELS[kind]}
                    {count > 0 && <span className="advisor-tab-count hide-sm">{count}</span>}
                  </button>
                );
              })}
            </div>
            <button
              type="button"
              className="ghost"
              disabled={generating != null || !effective}
              title={
                effective ? KIND_HINTS[activeTab] : "Turn on AI (Claude Code) in Settings first"
              }
              onClick={() => generate(activeTab)}
            >
              {generating ? KIND_BUSY[generating] : `Write a new ${KIND_LABELS[activeTab]}`}
            </button>
          </div>
          {generating && (
            <div className="muted" style={{ fontSize: 12, marginBottom: 8 }}>
              The model is reading the full portfolio digest and thinking across it — this can
              take a few minutes.
            </div>
          )}
          {actionError && <ErrorNote message={actionError} />}

          {reports.length === 0 && !effective ? (
            <EmptyState title="The AI is not set up">
              The advisor runs on your Claude plan through Claude Code on the server. Install
              it there and sign in, then switch AI on in{" "}
              <Link to="/settings">Settings</Link>.
            </EmptyState>
          ) : tabReports.length === 0 ? (
            <div className="muted" style={{ fontSize: 13, padding: "8px 0" }}>
              No {KIND_LABELS[activeTab]} report yet. {KIND_HINTS[activeTab]}.
            </div>
          ) : (
            selected && (
              <ReportView
                report={selected}
                picker={
                  tabReports.length > 1 ? (
                    <select
                      className="report-pick"
                      aria-label={`${KIND_LABELS[activeTab]} reports`}
                      value={selected?.id}
                      onChange={(e) =>
                        setSelectedByKind((s) => ({
                          ...s,
                          [activeTab]: Number(e.target.value),
                        }))
                      }
                    >
                      {tabReports.map((r, idx) => (
                        <option key={r.id} value={r.id}>
                          {fmtDateTime(r.created_at)} · {sessionLabel(r.created_at)}
                          {idx === 0 ? " — latest" : ""}
                          {pickerSummary(r.diff)}
                        </option>
                      ))}
                    </select>
                  ) : undefined
                }
                onDelete={() => deleteReport(selected.id)}
              />
            )
          )}
          <Hint label="what a report is">
            Each report is one deep pass over your whole portfolio: holdings, P&L, risk, goal,
            trades, watchlist and stored news. The model interprets the numbers, it never
            recomputes them. Expect a few minutes (longer at higher reasoning); it uses your Advisor
            model from Settings. The CIO review is the risk desk (verdicts on the standing calls,
            never sized orders); Moves is the sizing desk (one ranked book, sells funding buys); the
            Journal is the quarterly letter with its conduct audit.
          </Hint>
        </div>
      )}

      <div className="panel mt fold-group">
      <InvestorNotesPanel version={scorecardVersion} />

      <ScorecardPanel
        version={scorecardVersion}
        onChanged={() => setScorecardVersion((v) => v + 1)}
      />

      <DiscoveryPanel />
      </div>
    </>
  );
}
