import { FormEvent, useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import Chart from "../components/Chart";
import { Analysis, api } from "../api/client";
import { useFetch } from "../hooks/useFetch";
import { Field, EmptyState, ErrorNote, Pct, Spinner, ToneBadge } from "../components/ui";
import { buildTechnicalChartOption } from "../components/technicalChart";
import InsightsPanel from "../components/InsightsPanel";
import SentimentPanel from "../components/SentimentPanel";
import TickerInput from "../components/TickerInput";
import WatchButton from "../components/WatchButton";
import { fmtMoney } from "../format";
import { resolveTicker } from "../tickerSuggest";

const PERIODS = ["1mo", "3mo", "6mo", "1y", "2y", "5y"] as const;

/** Single research view: technical analysis + fundamentals/insights. */
export default function Research() {
  const [params, setParams] = useSearchParams();
  const ticker = (params.get("ticker") ?? "").toUpperCase();
  const period = params.get("period") ?? "1y";
  const [input, setInput] = useState(ticker);

  // Keep the input in sync with the URL ticker on back/forward navigation
  // (same fix as News.tsx) — the charts and insights already follow the param.
  useEffect(() => {
    setInput(ticker);
  }, [ticker]);

  const analysis = useFetch(
    () => (ticker ? api.analysis(ticker, period) : Promise.resolve(null)),
    [ticker, period],
  );
  const insights = useFetch(
    () => (ticker ? api.insights(ticker) : Promise.resolve(null)),
    [ticker],
  );

  // The range buttons live inside the chart panel, so a period flip must not
  // unmount it into a spinner (useFetch drops data on deps change). Keep the
  // last result on screen while the same ticker refetches; a new ticker still
  // starts from the spinner, never from the old entity's chart.
  const lastShown = useRef<{ ticker: string; data: Analysis } | null>(null);
  if (analysis.data) lastShown.current = { ticker, data: analysis.data };
  const shown =
    analysis.data ??
    (analysis.loading && lastShown.current?.ticker === ticker
      ? lastShown.current.data
      : null);

  function submit(e: FormEvent) {
    e.preventDefault();
    // The button means the same as Enter: a company name becomes its ticker.
    void resolveTicker(input, {
      known: () => api.knownTickers(),
      search: (q) => api.search(q),
    }).then((t) => {
      if (t) setParams({ ticker: t, period });
    });
  }

  return (
    <>
      <h1 className="page-title">Research</h1>
      <p className="page-sub hide-sm">
        Technical analysis, fundamentals, analyst view and news — in one place.
      </p>

      <div className="panel">
        <form onSubmit={submit} className="form-row one-line-sm">
          <Field label="Ticker">
            <TickerInput
              placeholder="e.g. AAPL"
              value={input}
              onChange={setInput}
              onPick={(t) => setParams({ ticker: t, period })}
              resolveOnEnter
              width={160}
            />
          </Field>
          <button type="submit">Research</button>
        </form>
      </div>

      {!ticker ? (
        <div className="panel mt">
          <EmptyState icon="🔍" title="Pick a ticker to research">
            Start typing to autocomplete from your holdings and watchlist — or any
            Yahoo Finance symbol.
          </EmptyState>
        </div>
      ) : (
        <>
          {analysis.error ? (
            <ErrorNote message={analysis.error} />
          ) : shown ? (
            <>
              <div className="panel mt">
                <div className="row-split">
                  <h3>{shown.ticker} — signal summary</h3>
                  <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                    {shown.quote?.price != null && (
                      <span style={{ fontWeight: 600 }}>
                        {fmtMoney(shown.quote.price, shown.quote.currency)}{" "}
                        <Pct value={shown.quote.day_change_pct} />
                        {(shown.quote.session === "pre" || shown.quote.session === "post") && (
                          <span className="muted" style={{ fontSize: 11, fontWeight: 400 }}>
                            {" "}
                            {shown.quote.session === "pre" ? "pre-mkt" : "after-hrs"}
                          </span>
                        )}
                      </span>
                    )}
                    <ToneBadge tone={shown.overall}>Overall: {shown.overall}</ToneBadge>
                    <WatchButton ticker={shown.ticker} />
                  </div>
                </div>
                <div className="signal-list">
                  {shown.signals.map((s, i) => (
                    <div className="signal-row" key={i}>
                      <ToneBadge tone={s.tone}>{s.signal}</ToneBadge>
                      <span>{s.detail}</span>
                    </div>
                  ))}
                </div>
              </div>

              <SentimentPanel ticker={ticker} />

              <div className="panel mt">
                <div className="row-split">
                  <h3>Price & indicators</h3>
                  <div className="chart-ranges">
                    {PERIODS.map((p) => (
                      <button
                        key={p}
                        type="button"
                        className={`ghost ${period === p ? "active" : ""}`}
                        onClick={() => setParams({ ticker, period: p })}
                      >
                        {p}
                      </button>
                    ))}
                  </div>
                </div>
                {/* Dim, don't unmount, while a period flip refetches. */}
                <div style={{ opacity: analysis.loading ? 0.55 : 1, transition: "opacity .15s" }}>
                  <Chart
                    option={buildTechnicalChartOption(shown)}
                    style={{ height: "min(720px, 78vh)" }}
                    notMerge
                  />
                </div>
              </div>
            </>
          ) : analysis.loading ? (
            <Spinner label={`Crunching ${ticker} charts…`} />
          ) : null}

          {insights.loading ? (
            <Spinner label="Gathering fundamentals & news…" />
          ) : insights.error ? (
            <ErrorNote message={`Insights: ${insights.error}`} />
          ) : insights.data ? (
            <InsightsPanel data={insights.data} quotePrice={shown?.quote?.price} />
          ) : null}
        </>
      )}
    </>
  );
}
