import { ACCENT, DOWN, GRID, INK, INK_MUTED, LINE, SURFACE_2, UP, WARM, X_LABEL } from "../chartTheme";
import { FormEvent, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import Chart from "../components/Chart";
import {
  api,
  MoodHistoryPoint,
  NewsArticle,
  NewsBrief,
  NewsSweepStatus,
  SweepTicker,
} from "../api/client";
import { useFetch } from "../hooks/useFetch";
import { fmtAge, fmtDayStamp, fmtStamp, fmtTime } from "../format";
import { safeHref } from "../safeHref";
import TickerDatalist from "../components/TickerDatalist";
import MarkdownLite from "../components/MarkdownLite";
import { Field, EmptyState, ErrorNote, Fold, Hint, Spinner, ToneBadge } from "../components/ui";

const MOOD_COLORS: Record<string, string> = {
  bullish: UP,
  neutral: INK_MUTED,
  bearish: DOWN,
};

function fmtScore(v: number | null | undefined): string {
  return v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(2);
}

function moodChartOption(points: MoodHistoryPoint[]) {
  return {
    backgroundColor: "transparent",
    tooltip: {
      trigger: "axis",
      backgroundColor: SURFACE_2,
      borderColor: LINE,
      textStyle: { color: INK },
      valueFormatter: (v: number | null) => (v == null ? "—" : v.toFixed(2)),
    },
    legend: { textStyle: { color: INK_MUTED }, top: 0 },
    grid: { left: 40, right: 12, top: 28, bottom: 24 },
    xAxis: {
      type: "category",
      data: points.map((p) => p.date),
      axisLine: { lineStyle: { color: LINE } },
      axisLabel: X_LABEL,
    },
    yAxis: {
      type: "value",
      min: -1,
      max: 1,
      splitLine: { lineStyle: { color: GRID } },
      axisLabel: { color: INK_MUTED },
    },
    series: [
      {
        name: "Your universe",
        type: "line",
        data: points.map((p) => p.avg_score),
        showSymbol: false,
        connectNulls: true,
        lineStyle: { width: 2, color: ACCENT },
      },
      {
        name: "Market",
        type: "line",
        data: points.map((p) => p.market_score),
        showSymbol: false,
        connectNulls: true,
        lineStyle: { width: 1.5, color: WARM },
      },
    ],
  };
}

export function MoodPanel({ reloadSignal }: { reloadSignal: number }) {
  const mood = useFetch(() => api.mood(), []);
  // Re-read the gauge when the parent signals a sentiment change (sweep /
  // analyze / deep-dive completed); reload() keeps the old data so the gauge
  // doesn't flicker to a spinner on refresh.
  const reloadRef = useRef(mood.reload);
  reloadRef.current = mood.reload;
  useEffect(() => {
    if (reloadSignal > 0) reloadRef.current();
  }, [reloadSignal]);
  if (mood.loading && !mood.data)
    return (
      <div className="panel mt">
        <Spinner label="Reading the mood…" />
      </div>
    );
  if (!mood.data)
    return (
      <div className="panel mt">
        <ErrorNote message={mood.error ?? "The mood could not be read."} />
      </div>
    );
  const m = mood.data;
  const rated = m.bullish + m.neutral + m.bearish;
  const seg = (n: number) => (rated > 0 ? `${(n / rated) * 100}%` : "0%");
  const chartPoints = m.history.filter(
    (h) => h.avg_score != null || h.market_score != null
  );

  return (
    <div className="panel mt">
      {mood.error && <ErrorNote message={mood.error} />}
      <div className="row-split">
        <h3>🌡️ Mood — {m.tickers} tracked tickers</h3>
        {m.label && (
          <ToneBadge tone={m.label}>
            {m.label} {fmtScore(m.avg_score)}
          </ToneBadge>
        )}
      </div>

      {rated > 0 ? (
        <>
          <div
            style={{
              display: "flex",
              height: 10,
              borderRadius: 5,
              overflow: "hidden",
              margin: "8px 0 4px",
            }}
            title={`${m.bullish} bullish · ${m.neutral} neutral · ${m.bearish} bearish`}
          >
            <div style={{ width: seg(m.bullish), background: MOOD_COLORS.bullish }} />
            <div style={{ width: seg(m.neutral), background: MOOD_COLORS.neutral }} />
            <div style={{ width: seg(m.bearish), background: MOOD_COLORS.bearish }} />
          </div>
          <div className="muted" style={{ fontSize: 12 }}>
            {m.bullish}↑ {m.neutral}→ {m.bearish}↓
            {m.unrated > 0 ? ` · ${m.unrated} unrated` : ""}
            {m.weighted_score != null &&
              ` · position-weighted ${fmtScore(m.weighted_score)}`}
          </div>
        </>
      ) : (
        <div className="muted">
          No sentiment yet — run a sweep to fetch and rate news.
        </div>
      )}

      <div
        style={{
          marginTop: 10,
          display: "flex",
          gap: 8,
          alignItems: "center",
          flexWrap: "wrap",
        }}
      >
        <strong style={{ fontSize: 13 }}>Market</strong>
        {m.market?.label ? (
          <>
            <ToneBadge tone={m.market.label}>
              {m.market.flipped ? "⚡ " : ""}
              {m.market.label} {fmtScore(m.market.avg_score)}
            </ToneBadge>
            {m.market.flipped && m.market.prev_label && (
              <span className="muted" style={{ fontSize: 12 }}>
                was {m.market.prev_label}
              </span>
            )}
          </>
        ) : (
          <span className="muted" style={{ fontSize: 12 }}>
            no market read yet — the next sweep fetches macro news too
          </span>
        )}
      </div>

      {m.flips.length > 0 && (
        <div style={{ marginTop: 10 }}>
          <strong style={{ fontSize: 13 }}>Recent flips</strong>
          <div className="mood-flips" style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 6 }}>
            {m.flips.slice(0, 8).map((f, i) => (
              <span
                key={i}
                className="muted"
                style={{ fontSize: 12, whiteSpace: "nowrap" }}
              >
                ⚡ <strong>{f.ticker === "MARKET" ? "Market" : f.ticker}</strong>{" "}
                <span style={{ color: MOOD_COLORS[f.from_label] }}>{f.from_label}</span>
                {" → "}
                <span style={{ color: MOOD_COLORS[f.to_label] }}>{f.to_label}</span> ·{" "}
                {f.date}
              </span>
            ))}
          </div>
        </div>
      )}

      {chartPoints.length >= 2 ? (
        <Chart option={moodChartOption(m.history)} style={{ height: 180 }} />
      ) : (
        rated > 0 && (
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
            Mood history builds up as daily sweeps run.
          </div>
        )
      )}
    </div>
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

function BriefPanel({ briefs }: { briefs: NewsBrief[] }) {
  const [latest, ...older] = briefs;
  const { bottomLine, rest } = splitBriefBottomLine(latest.content);
  return (
    <div className="panel mt">
      <h3 style={{ marginBottom: 2 }}>🧠 Deep-dive brief</h3>
      <div className="muted" style={{ fontSize: 12 }}>
        {briefMeta(latest)} · research input, <strong>not financial advice</strong>
      </div>
      {bottomLine ? (
        <>
          <div className="brief-bottom">
            <div className="brief-bottom-label">Bottom line</div>
            <MarkdownLite text={bottomLine} />
          </div>
          <Fold summary="the full brief">
            <MarkdownLite text={rest} />
          </Fold>
        </>
      ) : (
        <MarkdownLite text={latest.content} />
      )}
      {older.length > 0 && (
        <details style={{ marginTop: 10 }}>
          <summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>
            Previous briefs ({older.length})
          </summary>
          {older.map((b) => (
            <div key={b.id} style={{ borderTop: "1px solid var(--border, #ddd)", marginTop: 10 }}>
              <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
                {briefMeta(b)}
              </div>
              <MarkdownLite text={b.content} />
            </div>
          ))}
        </details>
      )}
    </div>
  );
}

/** One stored article (2026-09-09 review F19): the title in sentence case,
 * source · date · sentiment on one line, the model's one-paragraph read as
 * the body, and the scraped page text behind a fold — it was six lines of
 * "# Earnings, the Economic Calendar … Canonical HTML: https://…" per card. */
function ArticleCard({ article, onDelete }: { article: NewsArticle; onDelete: () => void }) {
  const date = article.published_at ?? article.fetched_at;
  const summary = article.sentiment_rationale;
  return (
    <div className="panel mt article-card">
      <div className="row-split" style={{ alignItems: "flex-start", flexWrap: "nowrap" }}>
        <a className="article-title" href={safeHref(article.url)} target="_blank" rel="noreferrer">
          {article.title || article.url}
        </a>
        <button className="danger" title="Remove stored article" onClick={onDelete}>
          ✕
        </button>
      </div>
      <div className="muted" style={{ fontSize: 12, margin: "4px 0 8px" }}>
        {article.source || "unknown source"} · {article.published_at ? "published" : "fetched"}{" "}
        {fmtDayStamp(date)}
        {article.sentiment && (
          <>
            {" "}
            <ToneBadge tone={article.sentiment}>
              {article.sentiment}
              {article.sentiment_score != null && ` ${article.sentiment_score.toFixed(2)}`}
            </ToneBadge>
          </>
        )}
      </div>
      {summary ? (
        <>
          <div
            style={{ fontSize: 13.5 }}
            title={article.sentiment_model ? `Rated by ${article.sentiment_model}` : undefined}
          >
            {summary}
          </div>
          <Fold summary="page text" className="small">
            <div className="muted" style={{ fontSize: 13 }}>
              {article.excerpt}
            </div>
          </Fold>
        </>
      ) : (
        <div style={{ fontSize: 13.5 }}>{article.excerpt}</div>
      )}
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
      return { text: "↻ fetching", color: "var(--st-run)" };
    case "analyze":
      return { text: "✦ analyzing", color: "var(--st-ai)" };
    case "deep_dive":
      return { text: "🧠 deep dive", color: "var(--st-ai)" };
    case "error":
      return { text: "✕ error", color: "var(--st-err)", title: t.error ?? undefined };
    case "stopped":
      return {
        text: "■ stopped",
        color: "var(--muted)",
        title: "The sweep was stopped while this ticker was in flight",
      };
    case "paused":
      return {
        text: "⏸ paused",
        color: "var(--st-warn)",
        title: "Quota ran out while this ticker was in flight — a re-run resumes it",
      };
    default: {
      if (t.error) return { text: "✕ error", color: "var(--st-err)", title: t.error };
      if (t.brief_written) return { text: "✓ brief", color: "var(--st-ok)" };
      if (t.deep_dive_skipped)
        return {
          text: "✓ no change",
          color: "var(--st-ok)",
          title: "No new articles since the last brief — deep dive skipped",
        };
      if (t.found === 0 && t.added === 0)
        return { text: "✓ no news", color: "var(--muted)" };
      return { text: "✓ done", color: "var(--st-ok)" };
    }
  }
}

function SweepPanel({ onComplete }: { onComplete: () => void }) {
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

  return (
    <div className="panel">
      <div className="row-split">
        <div>
          <h3 style={{ marginBottom: 2 }}>🧹 News sweep</h3>
          {sweep?.articles_fresh_at && (
            <div className="muted" style={{ fontSize: 12 }}>
              Last refresh{" "}
              <strong>
                {fmtAge(sweep.articles_fresh_at) === "now"
                  ? "just now"
                  : `${fmtAge(sweep.articles_fresh_at)} ago`}
              </strong>
              {" · "}
              {fmtStamp(sweep.articles_fresh_at)}
            </div>
          )}
        </div>
        <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
          {running ? (
            <button type="button" className="danger" disabled={stopping} onClick={stop}>
              {stopping ? "Stopping…" : "■ Stop"}
            </button>
          ) : (
            <button
              type="button"
              disabled={busy || ready === false}
              title={
                ready === false
                  ? "Turn on News web search and AI (Claude Code) in Settings first"
                  : "Sweep every holding and watchlist ticker"
              }
              onClick={start}
            >
              {busy ? "Starting…" : "▶ Run news sweep"}
            </button>
          )}
        </div>
      </div>

      <Hint>
        Runs fetch → analyze → deep dive for <strong>every holding and watchlist ticker</strong>{" "}
        with your News-page model, up to 8 tickers in flight; it pauses at the plan-usage
        thresholds set in Settings. It keeps running in the background even if you leave this
        page.
      </Hint>
      {error && <ErrorNote message={error} />}

      {sweep && sweep.state !== "idle" && (
        <div style={{ marginTop: 10 }}>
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
              ⏳ Rate-limited — backing off until{" "}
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
  );
}

const ARTICLE_PAGE = 8;
// Articles asked of the API at a time: the list shows a page of eight, the
// fetch covers five of them, and "Show more" past that asks for more.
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
  const ticker = (params.get("ticker") ?? "MARKET").toUpperCase();
  const [input, setInput] = useState(ticker);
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

  // Keep the input/select in sync with the URL ticker on back/forward
  // navigation. Leaving a ticker drops its notes; a result that lands later
  // is filed under it and shows on the way back.
  useEffect(() => {
    setInput(ticker);
    return () => say(ticker, {});
  }, [ticker]);

  function show(e: FormEvent) {
    e.preventDefault();
    const t = input.trim().toUpperCase();
    if (t) {
      setParams({ ticker: t });
      say(t, {});
    }
  }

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

  const holdingTickers = known.data?.holdings ?? [];
  const watchlistTickers = (known.data?.watchlist ?? []).filter(
    (t) => !holdingTickers.includes(t)
  );
  const ready = news.data != null;
  const effective = ready && news.data!.web_enabled;
  const llmEffective = ready && news.data!.llm_enabled && news.data!.llm_ready;
  const unanalyzed = ready ? news.data!.unanalyzed : 0;
  const summary = ready ? news.data!.sentiment : null;

  return (
    <>
      <h1 className="page-title">News</h1>
      <p className="page-sub hide-sm">
        The mood across your names, the market's deep-dive brief, and a ticker's stored
        articles — fetched on demand.
      </p>

      <SweepPanel
        onComplete={() => {
          if (ticker) news.reload();
          bumpMood(); // a sweep re-rates sentiment across every ticker
        }}
      />

      <MoodPanel reloadSignal={moodTick} />

      <div className="panel mt">
        <form onSubmit={show}>
          <div className="form-row">
            <Field label="Ticker">
              <div style={{ display: "flex", gap: 6 }}>
                <select
                  aria-label="Pick one of your tickers"
                  title="Pick one of your holdings or watchlist tickers"
                  value={
                    holdingTickers.includes(input) ||
                    watchlistTickers.includes(input) ||
                    input === "MARKET"
                      ? input
                      : ""
                  }
                  onChange={(e) => e.target.value && setInput(e.target.value)}
                  style={{ width: 130 }}
                >
                  <option value="">Pick yours…</option>
                  <option value="MARKET">📊 Market (macro)</option>
                  {holdingTickers.length > 0 && (
                    <optgroup label="Holdings">
                      {holdingTickers.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </optgroup>
                  )}
                  {watchlistTickers.length > 0 && (
                    <optgroup label="Watchlist">
                      {watchlistTickers.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </optgroup>
                  )}
                </select>
                <input
                  required
                  list="news-tickers"
                  aria-label="Ticker"
                  placeholder="or type any"
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  style={{ width: 120 }}
                />
                <TickerDatalist id="news-tickers" />
              </div>
            </Field>
            <button type="submit">Show news</button>
            {ticker && (
              <button
                type="button"
                className="quiet-sm"
                disabled={refreshing !== null || !effective}
                title={
                  effective
                    ? "Search the news feeds and store new articles"
                    : "Turn on News web search in Settings first"
                }
                onClick={refresh}
              >
                {refreshing ? `Searching${refreshing === ticker ? "" : ` ${refreshing}`}…` : "↻ Search for new articles"}
              </button>
            )}
            {ticker && ready && news.data!.total > 0 && (
              <button
                type="button"
                className="quiet-sm"
                disabled={analyzing !== null || !llmEffective || unanalyzed === 0}
                title={
                  !llmEffective
                    ? "Enable news sentiment in Settings first"
                    : unanalyzed === 0
                      ? "All stored articles are already analyzed"
                      : `Rate ${unanalyzed} unanalyzed article${unanalyzed === 1 ? "" : "s"} with the configured model`
                }
                onClick={analyze}
              >
                {analyzing ? `Analyzing${analyzing === ticker ? "" : ` ${analyzing}`}…` : "✦ Analyze sentiment"}
              </button>
            )}
            {ticker && ready && news.data!.total > 0 && (
              <button
                type="button"
                className="quiet-sm"
                disabled={diving !== null || !llmEffective}
                title={
                  llmEffective
                    ? "One deep reasoning pass across all stored articles — slow but thorough"
                    : "Enable news sentiment in Settings first"
                }
                onClick={deepDive}
              >
                {diving ? `Deep diving${diving === ticker ? "" : ` ${diving}`}…` : "🧠 Deep dive"}
              </button>
            )}
          </div>
        </form>
        {actionError && <ErrorNote message={actionError} />}
        {actionNote && (
          <div className="muted" style={{ fontSize: 12, marginTop: 8 }}>
            {actionNote}
          </div>
        )}
        {summary && (
          <div style={{ fontSize: 13, marginTop: 10 }}>
            Overall{" "}
            <ToneBadge tone={summary.label}>
              {summary.label} {summary.avg_score >= 0 ? "+" : ""}
              {summary.avg_score.toFixed(2)}
            </ToneBadge>{" "}
            <span className="muted">
              — {summary.bullish} bullish / {summary.neutral} neutral /{" "}
              {summary.bearish} bearish of {summary.analyzed} analyzed
            </span>
          </div>
        )}
      </div>

      {ticker && ready && news.data!.briefs.length > 0 && (
        <BriefPanel briefs={news.data!.briefs} />
      )}

      {!ticker ? (
        <div className="panel mt">
          <EmptyState icon="📰" title="Pick a ticker">
            Choose one of your holdings or type any Yahoo Finance symbol to see
            its stored news.
          </EmptyState>
        </div>
      ) : news.loading && !ready ? (
        // A reload (an action, or "Show more" past what is loaded) keeps the
        // list on screen: swapping it for the spinner collapsed the page
        // and threw the scroll position back up.
        <div className="panel mt">
          <Spinner label={`Loading ${ticker} news…`} />
        </div>
      ) : news.error && !ready ? (
        <div className="panel mt">
          <ErrorNote message={news.error} />
        </div>
      ) : ready && news.data!.total === 0 ? (
        <div className="panel mt">
          {effective ? (
            <EmptyState icon="📰" title={`No stored news for ${ticker} yet`}>
              Hit "Search for new articles" above to fetch recent coverage.
            </EmptyState>
          ) : (
            <EmptyState icon="🔌" title="News web search is off">
              News search uses free news feeds (Bing News, Yahoo Finance) — no key needed.
              Switch it on in <Link to="/settings">Settings</Link>.
            </EmptyState>
          )}
        </div>
      ) : (
        ready && (
          <>
            {news.error && <ErrorNote message={news.error} />}
            {!effective && (
              <div className="muted" style={{ fontSize: 12, marginTop: 12 }}>
                Showing stored articles. Web search is off or unconfigured — set
                it up in <Link to="/settings">Settings</Link> to fetch
                new ones.
              </div>
            )}
            {news.data!.articles.slice(0, visibleArticles).map((a) => (
              <ArticleCard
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
            {news.data!.total > visibleArticles && (
              <button
                type="button"
                className="secondary quiet-sm"
                style={{ marginTop: 8 }}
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
                {news.data!.total - visibleArticles} older articles
              </button>
            )}
          </>
        )
      )}
    </>
  );
}
