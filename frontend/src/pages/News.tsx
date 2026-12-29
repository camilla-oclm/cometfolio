import { ACCENT, DOWN, GRID, INK, INK_MUTED, LINE, SURFACE_2, UP, WARM, X_LABEL } from "../chartTheme";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import Chart from "../components/Chart";
import {
  api,
  MoodName,
  MoodReport,
  MoodTally,
  MoodTrendPoint,
  NewsArticle,
  NewsBrief,
  NewsSweepStatus,
  SweepTicker,
} from "../api/client";
import { useFetch } from "../hooks/useFetch";
import { fmtAge, fmtDay, fmtDayStamp, fmtStamp, fmtTime } from "../format";
import { dayLabel, groupByDay, shownNames, sourceName } from "../newsDays";
import { safeHref } from "../safeHref";
import TickerInput from "../components/TickerInput";
import MarkdownLite from "../components/MarkdownLite";
import PhoneFold from "../components/PhoneFold";
import { EmptyState, ErrorNote, Fold, Hint, Spinner } from "../components/ui";
import { moodTone } from "../newsMood";

const MARKET = "MARKET";

/** The rating as an arrow, so it does not rest on colour alone. */
const TONE_ARROW: Record<string, string> = { bullish: "↑", neutral: "→", bearish: "↓" };

function ToneArrow({ tone, title }: { tone: string | null; title?: string }) {
  return (
    <span className={`tone-arrow ${tone ?? "unrated"}`} title={title}>
      {tone ? TONE_ARROW[tone] ?? "·" : "·"}
    </span>
  );
}

function fmtScore(v: number | null | undefined): string {
  return v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2);
}

const points = (v: number | null) => (v == null ? "—" : `${v > 0 ? "+" : ""}${v}`);

function moodChartOption(trend: MoodTrendPoint[]) {
  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      backgroundColor: SURFACE_2,
      borderColor: LINE,
      textStyle: { color: INK },
      valueFormatter: points,
    },
    legend: { textStyle: { color: INK_MUTED }, top: 0 },
    grid: { left: 34, right: 6, top: 28, bottom: 22 },
    xAxis: {
      type: "category",
      data: trend.map((p) => p.date),
      axisLine: { onZero: false, lineStyle: { color: LINE } },
      axisTick: { show: false },
      axisLabel: { ...X_LABEL, formatter: (iso: string) => fmtDay(iso) },
    },
    yAxis: {
      type: "value",
      min: -100,
      max: 100,
      interval: 50,
      splitLine: { lineStyle: { color: GRID } },
      axisLabel: { color: INK_MUTED, formatter: points },
    },
    series: [
      {
        name: "Your shares",
        type: "line",
        data: trend.map((p) => p.yours),
        showSymbol: false,
        connectNulls: true,
        lineStyle: { width: 2, color: ACCENT },
      },
      {
        name: "The market",
        type: "line",
        data: trend.map((p) => p.market),
        showSymbol: false,
        connectNulls: true,
        lineStyle: { width: 1.5, color: WARM },
      },
    ],
  };
}

/** The mood read once for the page: the picker's chips and the panel share it.
 * Read again when `reloadSignal` moves (a sweep, an analysis or a deep dive
 * ended); reload() keeps the old data, so nothing flickers. */
export function useMood(reloadSignal: number) {
  const mood = useFetch(() => api.mood(), []);
  const reloadRef = useRef(mood.reload);
  reloadRef.current = mood.reload;
  useEffect(() => {
    if (reloadSignal > 0) reloadRef.current();
  }, [reloadSignal]);
  return mood;
}

/** One side of the week's news: its word, a bar, and the counts behind both. */
function MoodSide({ label, week }: { label: string; week: MoodTally | null }) {
  const part = (n: number) => `${(n / (week?.articles || 1)) * 100}%`;
  return (
    <div className="mood-side">
      <div className="mood-side-head">
        <span>{label}</span>
        {week ? (
          <span className={`tone-text ${moodTone(week)}`}>{week.tone}</span>
        ) : (
          <span className="muted">too little news</span>
        )}
      </div>
      {week && (
        <>
          <div className="mood-bar" aria-hidden="true">
            <div style={{ width: part(week.good), background: UP }} />
            <div style={{ width: part(week.neutral), background: INK_MUTED }} />
            <div style={{ width: part(week.bad), background: DOWN }} />
          </div>
          <div className="muted small">
            {week.good} good · {week.neutral} neutral · {week.bad} bad
          </div>
        </>
      )}
    </div>
  );
}

export function MoodPanel({ mood }: { mood: { data: MoodReport | null; error: string | null } }) {
  const m = mood.data;
  if (!m)
    return (
      <PhoneFold className="mood-panel" title="Mood" note={mood.error ? "not read" : "…"}>
        {mood.error ? <ErrorNote message={mood.error} /> : <div className="muted small">Reading the mood…</div>}
      </PhoneFold>
    );
  const rated = m.bullish + m.neutral + m.bearish > 0 || m.yours_week != null || m.market_week != null;

  return (
    <PhoneFold
      className="mood-panel"
      title="Mood"
      note={
        m.yours_week || m.market_week
          ? [m.yours_week?.tone, m.market_week && `market ${m.market_week.tone}`].filter(Boolean).join(" · ")
          : undefined
      }
      aside={<span className="h-note">articles of the last 7 days</span>}
    >
      {mood.error && <ErrorNote message={mood.error} />}
      {rated ? (
        <>
          <MoodSide label="Shares you hold or watch" week={m.yours_week} />
          <MoodSide label="The market" week={m.market_week} />
          <Hint label="how to read it">
            Every article is rated good, neutral or bad for the share it is about, or for the market as a whole. The
            two are counted apart, so they can disagree: news about single companies often reads well while the market
            falls. The word comes from the share of good articles minus the share of bad ones: 40 points or more is
            good, 10 to 39 fairly good, and the same downwards; in between it is mixed. The chart draws that
            difference, for the 7 days up to each day.
          </Hint>
        </>
      ) : (
        <div className="muted small">
          No ratings yet for your {m.tickers} tracked tickers: run a news sweep.
        </div>
      )}

      {m.trend.length >= 2 ? (
        <>
          <div className="muted small mood-chart-title">Good minus bad, in points</div>
          <Chart option={moodChartOption(m.trend)} style={{ height: 150 }} />
        </>
      ) : (
        rated && <div className="muted small">The chart builds up as news comes in.</div>
      )}

      {m.flips.length > 0 && (
        <Fold className="small" summary={`Shares whose rating changed (${m.flips.length})`}>
          <ul className="mood-flips">
            {m.flips.slice(0, 8).map((f, i) => (
              <li key={i}>
                <strong>{f.ticker === MARKET ? "Market" : f.ticker}</strong>{" "}
                <span className={`tone-text ${f.from_label}`}>{f.from_label}</span>
                {" → "}
                <span className={`tone-text ${f.to_label}`}>{f.to_label}</span>
                <span className="muted"> · {fmtDayStamp(`${f.date}T12:00:00`)}</span>
              </li>
            ))}
          </ul>
        </Fold>
      )}
    </PhoneFold>
  );
}

function briefMeta(brief: NewsBrief): string {
  return `${brief.model} · ${fmtStamp(brief.created_at)} · from ${
    brief.article_count
  } article${brief.article_count === 1 ? "" : "s"}`;
}

/** Pull a brief's "Bottom line" section out so it can lead (2026-09-09
 * mobile review F18: the whole eight-section brief rendered inline, about
 * six phone screens). Null when the brief has no such heading. */
export function splitBriefBottomLine(content: string): { bottomLine: string | null; rest: string } {
  const m = content.match(/^(#{2,4})\s*bottom line\s*$/im);
  if (!m || m.index == null) return { bottomLine: null, rest: content };
  const after = content.slice(m.index + m[0].length);
  const next = after.search(new RegExp(`^${m[1]}\\s`, "m"));
  const section = next === -1 ? after : after.slice(0, next);
  const rest = content.slice(0, m.index) + (next === -1 ? "" : after.slice(next));
  return { bottomLine: section.trim(), rest: rest.trim() };
}

/** The newest brief as a few lines, the rest on request: the page is for
 * scanning headlines, and the bottom line alone ran to six full lines. */
function Brief({ briefs }: { briefs: NewsBrief[] }) {
  const [open, setOpen] = useState(false);
  const [latest, ...older] = briefs;
  const { bottomLine, rest } = splitBriefBottomLine(latest.content);
  return (
    <section className="news-brief" aria-label="Deep-dive brief">
      <div className={open ? undefined : "clamped"}>
        <MarkdownLite text={bottomLine ?? latest.content} />
      </div>
      {open && bottomLine && (
        <div className="brief-rest">
          <MarkdownLite text={rest} />
        </div>
      )}
      {open && older.length > 0 && (
        <Fold className="small" summary={`Previous briefs (${older.length})`}>
          {older.map((b) => (
            <div key={b.id} className="older-brief">
              <div className="muted small">{briefMeta(b)}</div>
              <MarkdownLite text={b.content} />
            </div>
          ))}
        </Fold>
      )}
      <div className="news-brief-foot muted small">
        <button type="button" className="linklike" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
          {open ? "Show less" : "Read the full brief"}
        </button>
        <span title={`${briefMeta(latest)} · research input, not financial advice`}>
          {" · "}
          {fmtDayStamp(latest.created_at)}, from {latest.article_count} article
          {latest.article_count === 1 ? "" : "s"}
        </span>
      </div>
    </section>
  );
}

/** One stored article: a headline on one line; the model's reading, the page
 * text and the link open under it. */
function ArticleRow({ article, onDelete }: { article: NewsArticle; onDelete: () => void }) {
  const tone = article.sentiment;
  const score = article.sentiment_score != null ? ` ${article.sentiment_score.toFixed(2)}` : "";
  const summary = article.sentiment_rationale;
  return (
    <details className="news-row">
      <summary>
        <ToneArrow tone={tone} title={tone ? `${tone}${score}` : "not rated yet"} />
        <span className="news-headline">{article.title || article.url}</span>
        <span className="news-source">{sourceName(article.source)}</span>
      </summary>
      <div className="news-row-body">
        <p title={summary && article.sentiment_model ? `Rated by ${article.sentiment_model}` : undefined}>
          {summary || article.excerpt || "No text stored for this article."}
        </p>
        {summary && article.excerpt && (
          <Fold summary="page text" className="small">
            <div className="muted">{article.excerpt}</div>
          </Fold>
        )}
        <div className="news-row-foot">
          <a href={safeHref(article.url)} target="_blank" rel="noreferrer">
            Open the article ↗
          </a>
          {tone && (
            <span className={`tone-text ${tone}`}>
              {tone}
              {score}
            </span>
          )}
          <button type="button" className="linklike remove" title="Remove stored article" onClick={onDelete}>
            Remove
          </button>
        </div>
      </div>
    </details>
  );
}

/** Your tickers as one line of chips, each with its current rating, and a
 * field for any other symbol. */
function TickerPicker({
  names,
  market,
  current,
  onPick,
}: {
  names: MoodName[];
  market: string | null;
  current: string;
  onPick: (ticker: string) => void;
}) {
  const [all, setAll] = useState(false);
  const [typed, setTyped] = useState("");
  const shown = shownNames(names, current, all);
  const hidden = names.length - shown.length;
  const listed = current === MARKET || names.some((n) => n.ticker === current);
  const chip = (ticker: string, label: string, tone: string | null, title?: string, flipped = false) => (
    <button
      key={ticker}
      type="button"
      className={"news-chip" + (current === ticker ? " on" : "")}
      aria-pressed={current === ticker}
      title={title}
      onClick={() => onPick(ticker)}
    >
      <ToneArrow tone={tone} />
      {label}
      {flipped && (
        <span className="muted" title="The rating changed">
          {" "}
          new
        </span>
      )}
    </button>
  );
  return (
    <div className="news-picker" role="group" aria-label="Whose news">
      {chip(MARKET, "Market", market, "The market's own news feed")}
      {!listed && chip(current, current, null)}
      {shown.map((n) =>
        chip(
          n.ticker,
          n.ticker,
          n.label,
          (n.label ? `${n.label} ${fmtScore(n.avg_score)}` : "not rated yet") +
            ` · ${n.articles_7d} article${n.articles_7d === 1 ? "" : "s"} this week` +
            (n.held ? " · held" : " · watchlist"),
          n.flipped,
        ),
      )}
      {(hidden > 0 || all) && (
        <button type="button" className="linklike small" onClick={() => setAll((a) => !a)}>
          {all ? "fewer" : `+${hidden} more`}
        </button>
      )}
      <TickerInput
        className="news-other"
        placeholder="Other ticker…"
        ariaLabel="News for another ticker"
        value={typed}
        onChange={setTyped}
        onPick={(t) => {
          setTyped("");
          onPick(t.toUpperCase());
        }}
        resolveOnEnter
        width={150}
      />
    </div>
  );
}

const SWEEP_POLL_MS = 2000;

// Stages that mean "this ticker is in flight right now" — with several tickers
// in flight the singular current_ticker can't tell the whole story, the
// per-ticker stages can.
const SWEEP_ACTIVE_STAGES = new Set(["fetch", "analyze", "deep_dive"]);

const SWEEP_STATE_BADGE: Record<string, { text: string; color: string }> = {
  running: { text: "Running", color: "var(--st-run)" },
  done: { text: "Done", color: "var(--st-ok)" },
  stopped: { text: "Stopped", color: "var(--muted)" },
  paused_rate_limited: { text: "Paused — quota", color: "var(--st-warn)" },
  error: { text: "Error", color: "var(--st-err)" },
};

function sweepStageLabel(t: SweepTicker): { text: string; color: string; title?: string } {
  switch (t.stage) {
    case "pending":
      return { text: "·", color: "var(--muted)", title: "Waiting" };
    case "fetch":
      return { text: "fetching", color: "var(--st-run)" };
    case "analyze":
      return { text: "analyzing", color: "var(--st-ai)" };
    case "deep_dive":
      return { text: "deep dive", color: "var(--st-ai)" };
    case "error":
      return { text: "error", color: "var(--st-err)", title: t.error ?? undefined };
    case "stopped":
      return {
        text: "stopped",
        color: "var(--muted)",
        title: "The sweep was stopped while this ticker was in flight",
      };
    case "paused":
      return {
        text: "paused",
        color: "var(--st-warn)",
        title: "Quota ran out while this ticker was in flight — a re-run resumes it",
      };
    default: {
      if (t.error) return { text: "error", color: "var(--st-err)", title: t.error };
      if (t.brief_written) return { text: "brief written", color: "var(--st-ok)" };
      if (t.deep_dive_skipped)
        return {
          text: "no change",
          color: "var(--st-ok)",
          title: "No new articles since the last brief — deep dive skipped",
        };
      if (t.found === 0 && t.added === 0)
        return { text: "no news", color: "var(--muted)" };
      return { text: "done", color: "var(--st-ok)" };
    }
  }
}

/** The page's heading with the sweep beside it: when the news was last
 * refreshed and the button. The rest shows while a sweep runs or when one did
 * not finish; after a clean one it waits behind "Updated …". */
function NewsHead({ onComplete }: { onComplete: () => void }) {
  const [details, setDetails] = useState(false);
  const [sweep, setSweep] = useState<NewsSweepStatus | null>(null);
  const [ready, setReady] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const wasRunning = useRef(false);
  const onCompleteRef = useRef(onComplete);
  onCompleteRef.current = onComplete;

  useEffect(() => {
    let alive = true;
    api.newsSweepStatus().then((s) => alive && setSweep(s)).catch(() => {});
    api
      .settings()
      .then(
        (s) =>
          alive &&
          setReady(s.news_web_enabled && s.llm_enabled)
      )
      .catch(() => alive && setReady(null));
    return () => {
      alive = false;
    };
  }, []);

  // Poll while running; reload the page's data once on the running -> done edge.
  useEffect(() => {
    if (!sweep?.running) {
      if (wasRunning.current) {
        wasRunning.current = false;
        setStopping(false);
        onCompleteRef.current();
      }
      return;
    }
    wasRunning.current = true;
    let inFlight = false;
    const id = setInterval(async () => {
      if (inFlight) return; // serialize polls so a slow response can't arrive
      inFlight = true; //      out of order and regress the progress / re-fire onComplete
      try {
        setSweep(await api.newsSweepStatus());
      } catch {
        /* transient — keep the last snapshot */
      } finally {
        inFlight = false;
      }
    }, SWEEP_POLL_MS);
    return () => clearInterval(id);
  }, [sweep?.running]);

  async function start() {
    setBusy(true);
    setStopping(false);
    setError(null);
    try {
      setSweep(await api.startNewsSweep());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function stop() {
    setStopping(true); // the worker stops only after the current step (minutes)
    try {
      setSweep(await api.stopNewsSweep());
    } catch (e) {
      setStopping(false);
      setError((e as Error).message);
    }
  }

  const running = sweep?.running ?? false;
  const badge = sweep ? SWEEP_STATE_BADGE[sweep.state] : undefined;
  const throttled =
    sweep?.throttled_until != null && new Date(sweep.throttled_until) > new Date();
  const active = sweep?.tickers.filter((t) => SWEEP_ACTIVE_STAGES.has(t.stage)) ?? [];

  const showStatus =
    sweep != null &&
    sweep.state !== "idle" &&
    (details || running || (sweep.state !== "done" && sweep.state !== "stopped"));
  const age = sweep?.articles_fresh_at ? fmtAge(sweep.articles_fresh_at) : null;

  return (
    <>
      <div className="news-head">
        <h1 className="page-title">News</h1>
        <div className="news-sweep">
          <button
            type="button"
            className="linklike small"
            aria-expanded={details}
            title={sweep?.articles_fresh_at ? fmtStamp(sweep.articles_fresh_at) : undefined}
            onClick={() => setDetails((d) => !d)}
          >
            {age ? `Updated ${age === "now" ? "just now" : `${age} ago`}` : "About the sweep"}
          </button>
          {running ? (
            <button type="button" className="ghost" disabled={stopping} onClick={stop}>
              {stopping ? "Stopping…" : "Stop"}
            </button>
          ) : (
            <button
              type="button"
              className="ghost"
              disabled={busy || ready === false}
              title={
                ready === false
                  ? "Turn on News web search and AI (Claude Code) in Settings first"
                  : "Fetch and rate the news of every holding and watchlist ticker"
              }
              onClick={start}
            >
              {busy ? "Starting…" : "Run news sweep"}
            </button>
          )}
        </div>
      </div>
      {error && <ErrorNote message={error} />}
      {(details || showStatus) && (
      <div className="panel news-status">
      {details && (
        <p className="muted small">
          The sweep fetches, rates and writes a brief for{" "}
          <strong>every holding and watchlist ticker</strong> with your News model, up to 8 at a
          time. It pauses at the plan-usage thresholds set in Settings and keeps running if you
          leave this page.
        </p>
      )}
      {sweep && showStatus && (
        <div>
          {running && sweep.total > 0 && (
            <div className="bar-track">
              <div className="bar-fill" style={{ width: `${(sweep.completed / sweep.total) * 100}%` }} />
            </div>
          )}
          <div style={{ fontSize: 13 }}>
            {badge && <span style={{ color: badge.color, fontWeight: 600 }}>{badge.text}</span>}{" "}
            <span className="muted">
              {sweep.completed}/{sweep.total} tickers
              {sweep.workers > 1 ? ` · ${sweep.workers}×` : ""}
              {running && active.length === 1
                ? ` · on ${active[0].ticker} (${active[0].stage})`
                : ""}
              {running && active.length > 1
                ? ` · on ${active.map((t) => t.ticker).join(", ")}`
                : ""}
              {sweep.model ? ` · ${sweep.model}` : ""}
            </span>
          </div>
          {throttled && (
            <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
              Rate-limited — backing off until{" "}
              {fmtTime(new Date(sweep.throttled_until!))}, then resuming.
            </div>
          )}
          {sweep.message && (
            <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
              {sweep.message}
            </div>
          )}
          {/* The per-ticker chips fold away once the sweep is done (2026-09-09
              review F17: fifty-three chips took two phone screens). */}
          <Fold
            summary={`per ticker (${sweep.tickers.length})`}
            defaultOpen={running}
            className="small"
          >
            <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 4 }}>
              {sweep.tickers.map((t) => {
                const s = sweepStageLabel(t);
                return (
                  <span
                    key={t.ticker}
                    title={s.title}
                    style={{
                      fontSize: 12,
                      padding: "2px 8px",
                      borderRadius: 12,
                      border: "1px solid var(--border, #ddd)",
                      color: s.color,
                      maxWidth: "100%",
                      overflowWrap: "anywhere",
                    }}
                  >
                    <strong style={{ color: "var(--text, inherit)" }}>{t.ticker}</strong> {s.text}
                  </span>
                );
              })}
            </div>
          </Fold>
        </div>
      )}
      </div>
      )}
    </>
  );
}

const ARTICLE_PAGE = 15;
// Articles asked of the API at a time: the list shows a page, the fetch covers
// a few of them, and "Show more" past that asks for more.
const ARTICLE_FETCH = 40;

/** How many articles to ask for so that `visible` of them can be shown. */
export function articleLimit(visible: number): number {
  return Math.max(1, Math.ceil(visible / ARTICLE_FETCH)) * ARTICLE_FETCH;
}

export default function News() {
  const [params, setParams] = useSearchParams();
  // No ticker in the URL -> open on the MARKET macro feed: the page-level
  // read (mood, macro brief) is the natural landing view; deep links from
  // Research/Watchlist still carry their own ?ticker=.
  const ticker = (params.get("ticker") ?? MARKET).toUpperCase();
  const known = useFetch(() => api.knownTickers(), []);
  // Long-lived tickers hold hundreds of articles; render a page at a time.
  const [visibleArticles, setVisibleArticles] = useState(ARTICLE_PAGE);
  useEffect(() => setVisibleArticles(ARTICLE_PAGE), [ticker]);
  // The limit follows what is shown but is not a dependency: a changed
  // dependency drops the list while it refetches, reload() keeps it.
  const news = useFetch(
    () => (ticker ? api.news(ticker, articleLimit(visibleArticles)) : Promise.resolve(null)),
    [ticker]
  );
  // Which ticker each action is running for: it can outlast a switch.
  const [refreshing, setRefreshing] = useState<string | null>(null);
  const [analyzing, setAnalyzing] = useState<string | null>(null);
  const [diving, setDiving] = useState<string | null>(null);
  // Each action's note or error, filed under the ticker it was started for.
  const [outcomes, setOutcomes] = useState<Record<string, { note?: string; error?: string }>>({});
  const say = (t: string, outcome: { note?: string; error?: string }) =>
    setOutcomes((all) => ({ ...all, [t]: outcome }));
  const { note: actionNote, error: actionError } = outcomes[ticker] ?? {};
  // Bumped whenever an action re-rates sentiment, to refresh the mood gauge.
  const [moodTick, setMoodTick] = useState(0);
  const bumpMood = () => setMoodTick((t) => t + 1);
  const mood = useMood(moodTick);

  // Leaving a ticker drops its notes; a result that lands later is filed
  // under it and shows on the way back.
  useEffect(() => () => say(ticker, {}), [ticker]);

  async function refresh() {
    const started = ticker;
    setRefreshing(started);
    say(started, {});
    try {
      const r = await api.refreshNews(started);
      say(started, {
        note:
          r.added > 0
            ? `Added ${r.added} new article${r.added === 1 ? "" : "s"} (${r.found} found).`
            : `No new articles — ${r.found} found, all already stored.`,
      });
      news.reload();
    } catch (err) {
      say(started, { error: (err as Error).message });
    } finally {
      setRefreshing(null);
    }
  }

  async function analyze() {
    const started = ticker;
    setAnalyzing(started);
    say(started, {});
    try {
      const r = await api.analyzeNews(started);
      say(started, {
        note:
          r.analyzed === 0 && r.remaining === 0 && r.failed === 0
            ? "All stored articles are already analyzed."
            : `Analyzed ${r.analyzed} article${r.analyzed === 1 ? "" : "s"}` +
              (r.failed > 0 ? `, ${r.failed} failed` : "") +
              (r.remaining > 0 ? `, ${r.remaining} still pending` : "") +
              ".",
      });
      news.reload();
      bumpMood();
    } catch (err) {
      say(started, { error: (err as Error).message });
    } finally {
      setAnalyzing(null);
    }
  }

  async function deepDive() {
    const started = ticker;
    setDiving(started);
    say(started, {
      note: "Deep dive running — the model re-reads every stored article and thinks across them. This can take a few minutes.",
    });
    try {
      const brief = await api.deepDiveNews(started);
      say(started, {
        note: `Deep-dive brief written from ${brief.article_count} article${
          brief.article_count === 1 ? "" : "s"
        }.`,
      });
      news.reload();
      bumpMood();
    } catch (err) {
      say(started, { error: (err as Error).message });
    } finally {
      setDiving(null);
    }
  }

  // The chips come with the mood; until it is read, the names alone.
  const names: MoodName[] =
    mood.data?.names ??
    [
      ...(known.data?.holdings ?? []).map((t) => ({ t, held: true })),
      ...(known.data?.watchlist ?? [])
        .filter((t) => !known.data!.holdings.includes(t))
        .map((t) => ({ t, held: false })),
    ].map(({ t, held }) => ({
      ticker: t, held, label: null, avg_score: null, flipped: false, articles_7d: 0, latest_news_at: null,
    }));
  const ready = news.data != null;
  const effective = ready && news.data!.web_enabled;
  const llmEffective = ready && news.data!.llm_enabled && news.data!.llm_ready;
  const unanalyzed = ready ? news.data!.unanalyzed : 0;
  const summary = ready ? news.data!.sentiment : null;
  const busyLabel = (running: string | null, word: string, label: string) =>
    running ? `${word}${running === ticker ? "" : ` ${running}`}…` : label;

  return (
    <>
      <NewsHead
        onComplete={() => {
          news.reload();
          bumpMood(); // a sweep re-rates sentiment across every ticker
        }}
      />

      <TickerPicker
        names={names}
        market={mood.data?.market?.label ?? null}
        current={ticker}
        onPick={(t) => setParams({ ticker: t })}
      />

      <div className="news-cols">
        <div className="panel news-main">
          <div className="news-main-head">
            <h2>{ticker === MARKET ? "Market" : ticker}</h2>
            {summary && (
              <span
                className={`tone-text ${summary.label}`}
                title={`${summary.bullish} bullish, ${summary.neutral} neutral, ${summary.bearish} bearish of ${summary.analyzed} rated articles`}
              >
                {summary.label} {fmtScore(summary.avg_score)}
                <span className="muted rating-span">30-day average</span>
              </span>
            )}
            <div className="news-actions">
              <button
                type="button"
                className="ghost"
                disabled={refreshing !== null || !effective}
                title={
                  effective
                    ? "Search the news feeds and store new articles"
                    : "Turn on News web search in Settings first"
                }
                onClick={refresh}
              >
                {busyLabel(refreshing, "Searching", "New articles")}
              </button>
              {/* Only when there is something to rate. */}
              {(analyzing !== null || unanalyzed > 0) && (
                <button
                  type="button"
                  className="ghost"
                  disabled={analyzing !== null || !llmEffective || unanalyzed === 0}
                  title={
                    llmEffective
                      ? `Rate ${unanalyzed} unanalyzed article${unanalyzed === 1 ? "" : "s"} with the configured model`
                      : "Enable news sentiment in Settings first"
                  }
                  onClick={analyze}
                >
                  {busyLabel(analyzing, "Analyzing", "Analyze sentiment")}
                </button>
              )}
              {ready && news.data!.total > 0 && (
                <button
                  type="button"
                  className="ghost"
                  disabled={diving !== null || !llmEffective}
                  title={
                    llmEffective
                      ? "One deep reasoning pass across all stored articles — slow but thorough"
                      : "Enable news sentiment in Settings first"
                  }
                  onClick={deepDive}
                >
                  {busyLabel(diving, "Deep diving", "Deep dive")}
                </button>
              )}
            </div>
          </div>
          {actionError && <ErrorNote message={actionError} />}
          {actionNote && <div className="muted small news-note">{actionNote}</div>}

          {!ready ? (
            // A reload (an action, or "Show more" past what is loaded) keeps
            // the list on screen: swapping it for the spinner collapsed the
            // page and threw the scroll position back up.
            news.error && !news.loading ? (
              <ErrorNote message={news.error} />
            ) : (
              <Spinner label={`Loading ${ticker === MARKET ? "market" : ticker} news…`} />
            )
          ) : (
            <>
              {news.data!.briefs.length > 0 && <Brief key={ticker} briefs={news.data!.briefs} />}
              {news.error && <ErrorNote message={news.error} />}
              {news.data!.total === 0 ? (
                effective ? (
                  <EmptyState title={`No stored news for ${ticker} yet`}>
                    Press "New articles" above to fetch recent coverage.
                  </EmptyState>
                ) : (
                  <EmptyState title="News web search is off">
                    News search uses free news feeds (Bing News, Yahoo Finance) — no key needed.
                    Switch it on in <Link to="/settings">Settings</Link>.
                  </EmptyState>
                )
              ) : (
                <>
                  {!effective && (
                    <div className="muted small news-note">
                      Showing stored articles. Switch on web search in{" "}
                      <Link to="/settings">Settings</Link> to fetch new ones.
                    </div>
                  )}
                  {groupByDay(news.data!.articles.slice(0, visibleArticles)).map((g) => (
                    <section key={g.day} className="news-day">
                      <h3>{dayLabel(g.day)}</h3>
                      {g.articles.map((a) => (
                        <ArticleRow
                          key={a.id}
                          article={a}
                          onDelete={async () => {
                            try {
                              await api.deleteNewsArticle(ticker, a.id);
                              news.reload();
                            } catch (err) {
                              say(ticker, { error: (err as Error).message });
                            }
                          }}
                        />
                      ))}
                    </section>
                  ))}
                  {news.data!.total > visibleArticles && (
                    <button
                      type="button"
                      className="ghost news-more"
                      disabled={news.loading && visibleArticles >= news.data!.articles.length}
                      onClick={() => {
                        const next = visibleArticles + ARTICLE_PAGE;
                        setVisibleArticles(next);
                        // Past what is loaded: ask for a longer list (the loader
                        // reads the new count on the render this triggers).
                        if (next > news.data!.articles.length) news.reload();
                      }}
                    >
                      Show {Math.min(ARTICLE_PAGE, news.data!.total - visibleArticles)} more of{" "}
                      {news.data!.total - visibleArticles}
                    </button>
                  )}
                </>
              )}
            </>
          )}
        </div>
        <aside className="news-side">
          <MoodPanel mood={mood} />
        </aside>
      </div>
    </>
  );
}
