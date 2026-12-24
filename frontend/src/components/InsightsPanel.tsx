import { useState } from "react";

import { Insights as InsightsData } from "../api/client";
import Icon from "./Icons";
import { fmtCompact, fmtMoney, fmtNum, fmtPct } from "../format";
import { safeHref } from "../safeHref";

// Above this many characters the business summary starts collapsed: about
// five lines on a phone, enough to place the company, with the rest one tap
// away.
export const DESCRIPTION_COLLAPSE_CHARS = 320;

/** The business summary with a Read more / Show less toggle. Yahoo's
 * descriptions run one to three paragraphs; the panel used to cut them at
 * 600 characters, with no way to read the rest, and dressed every cut with
 * an ellipsis — on a phone the text simply stopped mid-sentence. */
export function Description({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const long = text.length > DESCRIPTION_COLLAPSE_CHARS;
  return (
    <div>
      <p className={"muted description" + (long && !open ? " clamped" : "")}>{text}</p>
      {long && (
        <button
          type="button"
          className="ghost"
          style={{ padding: "2px 10px", fontSize: 12 }}
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          {open ? "Show less" : "Read more"}
        </button>
      )}
    </div>
  );
}

/** The price the analyst block works from (review C9: Research showed two
 * "current prices", the header quote and this block's own). The header's
 * quote wins, so the two never disagree; without one the block's own figure
 * is labelled as the last close. */
export function analystPrice(
  headerPrice: number | null | undefined,
  blockPrice: number | null | undefined,
): { value: number | null; label: string } {
  if (headerPrice != null) return { value: headerPrice, label: "Price (as in the header)" };
  return { value: blockPrice ?? null, label: "Price at the last close" };
}

/** Fundamentals, quality screen, analyst view and news for one ticker.
 * `quotePrice` is the page header's live quote, when it has one. */
export default function InsightsPanel({ data, quotePrice }: { data: InsightsData; quotePrice?: number | null }) {
  const f = data.fundamentals;
  const a = data.analyst;
  const score = data.score;
  // Yahoo reports the prices and the market cap in the stock's quote currency
  const ccy = typeof f.currency === "string" && f.currency ? f.currency : "USD";
  // Cash flow comes out of the statements, which a foreign company listed in
  // the US keeps in its own currency.
  const cashCcy = typeof f.free_cash_flow_currency === "string" ? f.free_cash_flow_currency : ccy;
  const price = analystPrice(quotePrice, a.current_price);

  return (
    <>
      <div className="panel mt">
        <div className="row-split">
          <div>
            <h2 style={{ margin: 0 }}>
              {String(f.name ?? data.ticker)}{" "}
              <span className="muted" style={{ fontWeight: 400 }}>
                {data.ticker}
              </span>
            </h2>
            <div className="muted">
              {[f.sector, f.industry].filter(Boolean).join(" · ") || "—"}
            </div>
          </div>
        </div>
        {f.summary ? <Description text={String(f.summary)} /> : null}
      </div>

      <div className="grid side-320 mt">
        <div className="panel">
          <h3>Quality screen</h3>
          <div className="score-ring" style={{ color: scoreColor(score.total) }}>
            {score.total == null ? "—" : `${score.total}/100`}
          </div>
          <div className="muted" style={{ fontSize: 12, marginBottom: 12 }}>
            Share of simple checks passed — a screen, not a verdict.
          </div>
          {score.buckets.map((b) => (
            <div key={b.name} style={{ marginBottom: 14 }}>
              <div className="row-split" style={{ marginBottom: 4 }}>
                <span style={{ textTransform: "capitalize", fontWeight: 600 }}>{b.name}</span>
                <span className="muted">{b.score == null ? "n/a" : `${b.score}%`}</span>
              </div>
              <div className="bar-track">
                <div
                  className="bar-fill"
                  style={{ width: `${b.score ?? 0}%`, background: scoreColor(b.score) }}
                />
              </div>
              {b.checks.map((c, i) => (
                <div className="check-row" key={i}>
                  <span
                    className={`check-mark ${c.passed == null ? "none" : c.passed ? "yes" : "no"}`}
                    title={c.passed == null ? "No data" : c.passed ? "Passed" : "Not passed"}
                  >
                    {c.passed == null ? "·" : <Icon name={c.passed ? "check" : "close"} inline />}
                  </span>
                  <span style={{ fontSize: 13 }}>
                    {c.check} <span className="muted">({c.detail})</span>
                  </span>
                </div>
              ))}
            </div>
          ))}
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
          <div className="panel">
            <h3>Key fundamentals</h3>
            <div className="kv-grid">
              <KV k="Market cap" v={fmtCompact(numOrNull(f.market_cap), ccy)} />
              <KV k="P/E (trailing)" v={fmtNum(numOrNull(f.trailing_pe))} />
              <KV k="P/E (forward)" v={fmtNum(numOrNull(f.forward_pe))} />
              <KV k="PEG ratio" v={fmtNum(numOrNull(f.peg_ratio))} />
              <KV k="Price/book" v={fmtNum(numOrNull(f.price_to_book))} />
              <KV k="Profit margin" v={fmtPct(numOrNull(f.profit_margin_pct), false)} />
              <KV k="Operating margin" v={fmtPct(numOrNull(f.operating_margin_pct), false)} />
              <KV k="Return on equity" v={fmtPct(numOrNull(f.roe_pct), false)} />
              <KV k="Revenue growth" v={fmtPct(numOrNull(f.revenue_growth_pct))} />
              <KV k="Earnings growth" v={fmtPct(numOrNull(f.earnings_growth_pct))} />
              <KV k="Debt/equity" v={fmtNum(numOrNull(f.debt_to_equity), 0)} />
              <KV k="Free cash flow" v={fmtCompact(numOrNull(f.free_cash_flow), cashCcy)} />
              <KV k="Dividend yield" v={fmtPct(numOrNull(f.dividend_yield_pct), false)} />
              <KV k="Beta" v={fmtNum(numOrNull(f.beta))} />
              <KV k="52-week low" v={fmtMoney(numOrNull(f.fifty_two_week_low), ccy)} />
              <KV k="52-week high" v={fmtMoney(numOrNull(f.fifty_two_week_high), ccy)} />
            </div>
          </div>

          <div className="panel">
            <h3>Analyst view</h3>
            {a.recommendation || a.target_mean ? (
              <div className="kv-grid">
                <KV k="Consensus" v={(a.recommendation ?? "—").replace(/_/g, " ")} cap />
                <KV k="Analysts" v={a.analyst_count == null ? "—" : String(a.analyst_count)} />
                <KV k={price.label} v={fmtMoney(price.value, ccy)} />
                <KV k="Target (low)" v={fmtMoney(a.target_low, ccy)} />
                <KV k="Target (mean)" v={fmtMoney(a.target_mean, ccy)} />
                <KV k="Target (high)" v={fmtMoney(a.target_high, ccy)} />
                <KV
                  k="Upside to mean"
                  v={
                    a.target_mean && price.value
                      ? fmtPct((a.target_mean / price.value - 1) * 100)
                      : "—"
                  }
                />
              </div>
            ) : (
              <span className="muted">No analyst coverage data available.</span>
            )}
          </div>

          <div className="panel">
            <h3>Recent news</h3>
            {data.news.length === 0 ? (
              <span className="muted">No recent news found.</span>
            ) : (
              data.news.map((n, i) => (
                <div className="news-item" key={i}>
                  {n.link ? (
                    <a href={safeHref(n.link)} target="_blank" rel="noreferrer">
                      {n.title}
                    </a>
                  ) : (
                    n.title
                  )}
                  <div className="meta">
                    {[n.publisher, n.published?.slice(0, 10)].filter(Boolean).join(" · ")}
                  </div>
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </>
  );
}

function KV({ k, v, cap = false }: { k: string; v: string; cap?: boolean }) {
  return (
    <div className="kv">
      <div className="k">{k}</div>
      <div className="v" style={cap ? { textTransform: "capitalize" } : undefined}>
        {v}
      </div>
    </div>
  );
}

function numOrNull(v: string | number | null | undefined): number | null {
  return typeof v === "number" ? v : null;
}

function scoreColor(score: number | null): string {
  if (score == null) return "var(--muted)";
  if (score >= 70) return "var(--green)";
  if (score >= 40) return "var(--amber)";
  return "var(--red)";
}
