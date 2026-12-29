// Typed client for the FastAPI backend. The Vite dev server proxies /api.
import { shareFetch } from "./shared";
import type { SymbolMatch } from "../tickerSuggest";

// RSU = company stock grant: shares at a vest price (sets cost basis),
// no cash consumed — see the backend TxType for full semantics.
export type TxType = "BUY" | "SELL" | "DIVIDEND" | "RSU";

// A resting broker order recorded by hand (open → filled | cancelled).
// A market order has no limit_price — it executes at the (next) open.
export interface OpenOrder {
  id: number;
  ticker: string;
  side: "BUY" | "SELL";
  order_type: "limit" | "stop" | "market";
  quantity: number;
  limit_price: number | null;
  currency: string;
  placed_at: string;
  notes: string;
  status: "open" | "filled" | "cancelled" | string;
  created_at: string;
  resolved_at: string | null;
  filled_transaction_id: number | null;
  /** The advisor call this order was placed to answer (the Placed button);
   * null for hand-recorded orders. */
  advice_call_id: number | null;
}

// List row: open orders carry a live read (last price, trigger distance,
// crossed = the market traded through the trigger — reconcile with broker).
export interface OpenOrderRow extends OpenOrder {
  last_price: number | null;
  distance_pct: number | null;
  crossed: boolean;
  est_value: number | null;
}

export interface OpenOrderCreate {
  ticker: string;
  side: "BUY" | "SELL";
  order_type: "limit" | "stop" | "market";
  quantity: number;
  limit_price: number | null;
  placed_at?: string;
  notes?: string;
  /** The call this order answers (must match its ticker and side). */
  advice_call_id?: number | null;
}

/** The broker's free-trade allowance as a counter (null until a budget is
 * set in Settings): slots used this period by recorded trades, resting
 * orders that would use one more on filling, what is left, when it renews. */
export interface TradeSlots {
  budget: number;
  used: number;
  resting: number;
  remaining: number;
  period_start: string;
  renews_on: string;
}

export interface Transaction {
  id: number;
  ticker: string;
  type: TxType;
  date: string;
  quantity: number;
  price: number;
  fees: number;
  notes: string;
  created_at: string;
  /** The advisor call this trade answers (the Filled button, 2026-09-10). */
  advice_call_id?: number | null;
  // Display currency (suffix-derived) + per-row P&L, computed on list
  // reads. SELL: realized vs the average cost sold. BUY: price-only %
  // from purchase to the last STORED close (a stat, not accounting).
  // DIVIDEND: neither — the amount already is the income.
  currency: string;
  realized_pnl: number | null;
  realized_pnl_pct: number | null;
  since_pct: number | null;
  /** SELL rows: how far the sale exceeds the position held at that point
   * (earlier buys missing from the log); null otherwise. */
  oversold_by?: number | null;
}

export interface TransactionCreate {
  ticker: string;
  type: TxType;
  date: string;
  quantity: number;
  price: number;
  fees: number;
  notes: string;
  /** The resting order this fill executes (✓ flow) — links exactly that order. */
  order_id?: number | null;
  /** Names the call this fill answers — the scorecard reads it as acting on that call whatever the date. */
  advice_call_id?: number | null;
  /** Record a SELL larger than the position held anyway (earlier buys missing). */
  allow_oversell?: boolean;
}

/** What POST /api/portfolio/splits rescaled, for the inline confirmation.
 * ratio = shares after ÷ shares before (2 = 2-for-1, 0.5 = a 1-for-2
 * reverse split): every per-share record of the ticker is adjusted and its
 * stored price history dropped so the next refresh fetches split-adjusted
 * bars. */
export interface SplitResult {
  ticker: string;
  ratio: number;
  effective_date: string;
  transactions_adjusted: number;
  orders_adjusted: number;
  alerts_adjusted: number;
  watchlist_adjusted: number;
  calls_adjusted: number;
  price_bars_purged: number;
}

/** A split Yahoo lists that the book may not include yet (stage 9).
 * state: "offer" (the trades before it are on the old basis: Apply), "check"
 * (the prices can't tell; reason: no_prices | no_priced_trades | small_ratio
 * | unclear) or "mixed" (some trades look adjusted, some don't: no Apply).
 * trades = how many trades Apply would rescale. */
export interface SplitOffer {
  ticker: string;
  date: string;
  ratio: number;
  label: string;
  state: "offer" | "check" | "mixed" | string;
  reason: string;
  trades: number;
  held: boolean;
}

export interface SplitOffers {
  offers: SplitOffer[];
  dismissed: { ticker: string; date: string; ratio: number; label: string }[];
}

/** A dividend the book looks owed and has no record of: shares held before
 * the ex-date × Yahoo's amount per share, gross (before tax), in the
 * ticker's currency. Not a transaction until confirmed. */
export interface DividendSuggestion {
  ticker: string;
  ex_date: string;
  shares: number;
  per_share: number;
  amount: number;
  currency: string;
}

/** A ticker whose suggestions wait: "split" (detail names it), "unit"
 * (pence or pounds unknown) or "currency" (paid in another currency). */
export interface DividendWaiting {
  ticker: string;
  reason: "split" | "unit" | "currency" | string;
  detail: string;
}

export interface DividendSuggestions {
  suggestions: DividendSuggestion[];
  dismissed: DividendSuggestion[];
  waiting: DividendWaiting[];
  /** When a dividend history was last read from Yahoo; null = never. */
  checked_at: string | null;
}

export interface DividendConfirm {
  ticker: string;
  ex_date: string;
  /** The transaction's date; the ex-date when left out. */
  paid_on?: string;
  /** What was received; the gross suggestion when left out. */
  amount?: number;
  notes?: string;
}

export interface IncomePeriod {
  key: string; // "2026-11" or "2026"
  total: number;
  by_ticker: Record<string, number>;
}

export interface IncomeHolding {
  ticker: string;
  currency: string;
  shares: number;
  dps_12m: number | null;
  forward: number | null;
  forward_base: number | null;
  yield_on_cost_pct: number | null;
  received_12m: number;
  /** Why there is no estimate: "split" | "unit" | "currency" | "no_history"; "" = fine. */
  note: string;
}

/** Recorded dividends in the base currency at each payment date's rate. */
export interface IncomeReport {
  base_currency: string;
  months: IncomePeriod[];
  years: IncomePeriod[];
  /** Every ticker that paid, biggest over the 24 months first: the chart's order. */
  tickers: string[];
  recorded_count: number;
  last_12m: number;
  prior_12m: number;
  forward_12m: number | null;
  forward_incomplete: boolean;
  holdings: IncomeHolding[];
  unconverted: string[];
}

// ---------- The Tax page (stage 12, E2): GET /api/portfolio/tax ----------
// Native amounts are in the ticker's (or the cash row's) own currency; the
// *_tax ones in the report's tax currency at the rate of each row's own date.
// null = not known (no stored rate, or no cost for shares the book did not
// hold). Flags: "no_rate", "no_buy_rate", "currency_unknown", "oversold",
// "split".

export type TaxMethod = "average" | "fifo";

export interface TaxSalePart {
  /** "lot" (first in, first out), "pool" (average cost) or "unmatched". */
  kind: "lot" | "pool" | "unmatched";
  quantity: number;
  /** A lot: its purchase date. The pool: the average purchase date, by quantity. */
  acquired: string | null;
  /** The pool: the first purchase since the holding was last empty. */
  held_since: string | null;
  days_held: number | null;
  source: string;
  lot_id: number | null;
  rate_buy: number | null;
  proceeds: number;
  cost: number | null;
  gain: number | null;
  proceeds_tax: number | null;
  cost_tax: number | null;
  gain_tax: number | null;
}

export interface TaxSale {
  transaction_id: number | null;
  date: string;
  ticker: string;
  currency: string;
  quantity: number;
  quantity_matched: number;
  fees: number;
  price: number;
  rate: number | null;
  proceeds: number | null;
  cost: number | null;
  gain: number | null;
  proceeds_tax: number | null;
  cost_tax: number | null;
  gain_tax: number | null;
  /** In the converted totals. */
  counted: boolean;
  acquired: string | null;
  held_since: string | null;
  days_held: number | null;
  lots: number;
  unmatched_quantity: number;
  unmatched_proceeds: number | null;
  unmatched_proceeds_tax: number | null;
  parts: TaxSalePart[];
  flags: string[];
}

export interface TaxDividendPayment {
  transaction_id: number | null;
  date: string;
  ticker: string;
  currency: string;
  amount: number;
  rate: number | null;
  amount_tax: number | null;
  flags: string[];
}

export interface TaxDividendTicker {
  ticker: string;
  currency: string;
  count: number;
  amount: number;
  amount_tax: number;
  left_out: number;
  payments: TaxDividendPayment[];
}

export interface TaxCashIncome {
  id: number | null;
  date: string;
  kind: "interest" | "reward" | string;
  currency: string;
  amount: number;
  rate: number | null;
  amount_tax: number | null;
  notes: string;
  flags: string[];
}

export interface TaxFee {
  transaction_id: number | null;
  date: string;
  ticker: string;
  type: string;
  currency: string;
  fees: number;
  rate: number | null;
  fees_tax: number | null;
  flags: string[];
}

export interface TaxSplitRead {
  ticker: string;
  date: string;
  ratio: number;
  label: string;
  factor: number | null;
  transaction_id: number | null;
  trade_type: string;
  trade_date: string;
  trade_quantity: number;
  trade_price: number;
}

export interface TaxAmountTotal {
  count: number;
  amount: number;
  left_out: number;
}

export interface TaxTotals {
  sales: {
    count: number;
    counted: number;
    left_out: number;
    proceeds: number;
    cost: number;
    gain: number;
    gains: number;
    losses: number;
    unmatched_count: number;
    unmatched_proceeds: number;
    unmatched_left_out: number;
  };
  dividends: TaxAmountTotal;
  interest: TaxAmountTotal;
  rewards: TaxAmountTotal;
  fees: TaxAmountTotal;
}

export interface TaxNativeTotal {
  currency: string;
  sales: number;
  proceeds: number;
  cost: number;
  gain: number;
  dividends: number;
  interest: number;
  rewards: number;
  fees: number;
}

export interface TaxReport {
  year: number;
  method: TaxMethod;
  currency: string;
  base_currency: string;
  /** The saved settings the page starts from. */
  defaults: { method: TaxMethod; currency: string };
  /** Years with a sale, a dividend, interest or a reward, newest first. */
  years: number[];
  methods: TaxMethod[];
  currencies: string[];
  sales: TaxSale[];
  dividends: TaxDividendTicker[];
  interest: TaxCashIncome[];
  fees: TaxFee[];
  splits: TaxSplitRead[];
  totals: TaxTotals;
  native_totals: TaxNativeTotal[];
}

export interface TaxQuery {
  year?: number;
  method?: TaxMethod;
  currency?: string;
}

/** The query string of a tax request ("" when nothing is picked yet: the
 * server's defaults). */
export function taxQuery(q: TaxQuery, format?: "csv"): string {
  const params = new URLSearchParams();
  if (q.year != null) params.set("year", String(q.year));
  if (q.method) params.set("method", q.method);
  if (q.currency) params.set("currency", q.currency);
  if (format) params.set("format", format);
  const text = params.toString();
  return text ? `?${text}` : "";
}

export interface Holding {
  ticker: string;
  name: string;
  /** Quote currency; avg_cost/cost_basis/last_price are native. Cost basis
   * in base currency uses purchase-date FX rates, so
   * unrealized_pnl = price_pnl + fx_pnl exactly. */
  currency: string;
  quantity: number;
  avg_cost: number;
  cost_basis: number;
  fx_rate: number | null;
  cost_basis_base: number | null;
  last_price: number | null;
  /** Last completed regular-session close, and which session last_price is
   * from ("pre" | "regular" | "post" | "closed" | null). During pre/post
   * last_price IS the extended print — price vs last_close is the
   * extended-hours move; day_change_pct stays anchored on the prior close. */
  last_close: number | null;
  session: string | null;
  /** Which extended-hours print last_price is ("pre" | "post"); null for a
   * regular-session print or one equal to the close. Unlike `session` it
   * survives the print going stale: on a Saturday the row still shows
   * Friday's after-hours price, and this still says "post" while session
   * has moved on to "closed". Drives the Pre/AH column; `session` keeps its
   * meaning for the orders logic. Optional until the backend ships it. */
  extended?: "pre" | "post" | null;
  market_value: number | null;
  day_change_pct: number | null;
  unrealized_pnl: number | null;
  unrealized_pnl_pct: number | null;
  price_pnl: number | null;
  fx_pnl: number | null;
  /** Money-weighted return of the position's current episode (since it was
   * last flat) — annualized only when held a year or more (xirr_annualized),
   * cumulative before. */
  xirr_pct: number | null;
  xirr_annualized: boolean;
  weight_pct: number | null;
  sector: string;
  /** The share's price change over 1 week, 1 month and the year to date (%),
   * from stored closes; null when stale or the history is too short. Not the
   * owner's return: the closes are adjusted for splits and usually dividends;
   * no currency effect. */
  return_1w?: number | null;
  return_1m?: number | null;
  return_ytd?: number | null;
  /** Next known report date (YYYY-MM-DD) from the earnings-calendar cache;
   * null when unknown (no key, EU listing, nothing scheduled yet). */
  next_earnings: string | null;
}

export interface PortfolioSummary {
  base_currency: string;
  total_value: number;
  total_cost_basis: number;
  unrealized_pnl: number;
  unrealized_pnl_pct: number;
  unrealized_price_pnl: number;
  unrealized_fx_pnl: number;
  realized_pnl: number;
  dividends: number;
  /** Money-weighted return (XIRR) over the whole history — annualized only
   * once the history spans a year (xirr_annualized), cumulative before. */
  xirr_pct: number | null;
  xirr_annualized: boolean;
  xirr_since: string | null;
  /** Derived uninvested cash; null when not derivable. */
  cash_total: number | null;
  day_change: number;
  day_change_pct: number;
  holdings_count: number;
  unpriced_count: number;
  unpriced_tickers: string[];
  /** Names whose realized P&L and dividends are left out: no exchange rate. */
  unconverted_tickers: string[];
}

export interface CashPosition {
  currency: string;
  balance: number;
  balance_base: number | null;
  flows_in: number;
  flows_out: number;
  invested: number;
  proceeds: number;
  dividends: number;
  /** Earmarked by resting open BUY orders (qty × limit/stop price). */
  reserved: number;
  /** On its way in from resting open SELL orders. */
  incoming: number;
  /** balance − reserved. */
  free: number;
}

export interface CashReport {
  base_currency: string;
  positions: CashPosition[];
  total_base: number | null;
  /** total_base net of order reservations. */
  total_free_base: number | null;
  has_flows: boolean;
}

export interface Settings {
  base_currency: string;
  supported_currencies: string[];
  /** Benchmark ticker the performance/risk endpoints compare against. */
  benchmark: string;
  /** News web search (free feeds, no key) and the AI features (Claude Code on the owner's plan). */
  news_web_enabled: boolean;
  llm_enabled: boolean;
  alphavantage_configured: boolean;
  // Per-feature Claude model + reasoning level — News, the Advisor and Ask
  // can run on different models. Effective values (the scope default when unset).
  news_model: string;
  news_think: string;
  advisor_model: string;
  advisor_think: string;
  /** Ask the advisor. */
  ask_model: string;
  ask_think: string;
  // The Claude models -> the reasoning levels each accepts; the Settings
  // model/reasoning dropdowns render from this.
  supported_models: Record<string, string[]>;
  /** The news sweep stands down at these plan-meter percentages (0 = off). */
  claude_guard_session_pct: number;
  claude_guard_week_pct: number;
  /** Pause the news sweep when the plan meters can't be read (off by default). */
  claude_guard_pause_unreadable: boolean;
  // Discord alert push: the webhook URL is a secret — "configured" says one
  // is stored server-side, the URL itself is never returned.
  discord_alerts_enabled: boolean;
  discord_configured: boolean;
  /** One Discord push the day before a holding reports (off by default). */
  earnings_reminder_enabled: boolean;
  // Comma-separated tickers of deliberate long-term positions kept out of
  // the advisor's trade calls (flagged CORE HOLD in every digest).
  core_holdings: string;
  // Free-text mandate (risk tolerance, caps, floors, exclusions) — leads
  // every advisor digest as INVESTOR POLICY; empty = no stated mandate.
  investor_policy: string;
  // (The single risk cluster that lived here became the themes of
  // /api/themes on 2026-11-01 — see Theme.)
  // The broker's free-trade allowance: trades per period and the day of the
  // month it renews on (both strings; an empty budget = no counter).
  trade_slots_per_month: string;
  trade_slots_reset_day: string;
  /** The soft minimum per trade in the base currency (conduct checks); "" = off. */
  conduct_min_trade_amount: string;
  /** Nothing is recorded yet and the welcome page was not closed: open on it. */
  welcome: boolean;
  /** The Tax page's defaults: the effective tax currency (the base currency
   * until one is saved), whether it still follows the base, and the method. */
  tax_currency: string;
  tax_currency_follows_base: boolean;
  tax_method: TaxMethod;
}

export type PlanMeters = "readable" | "unreadable" | "not_applicable";

/** GET /api/settings/claude-status — the Claude Code CLI on the server. */
export interface ClaudeStatus {
  installed: boolean;
  version: string | null;
  logged_in: boolean;
  plan: string | null;
  auth_method: string | null;
  /** The plan meters from `claude /usage`; null when unreadable. */
  usage: {
    session_pct: number;
    session_resets_at: string | null;
    week_pct: number | null;
    week_resets_at: string | null;
  } | null;
  /** Could the meters be read? "unreadable" = signed in on a plan and
   * /usage gave nothing the server understands (the usage guard is blind);
   * "not_applicable" = not installed, not signed in, or a login without plan
   * meters (an API key). */
  plan_meters: PlanMeters | null;
  /** Calls the app made today and what they would cost on the API (the plan charges nothing per call). */
  today: { date: string; calls: number; cost_usd: number; by_model: Record<string, number> };
}

/** Partial update: omitted fields are unchanged; an empty key clears. */
export interface SettingsUpdate {
  welcome_done?: boolean;
  base_currency?: string;
  benchmark?: string;
  news_web_enabled?: boolean;
  llm_enabled?: boolean;
  alphavantage_api_key?: string;
  news_model?: string;
  news_think?: string;
  advisor_model?: string;
  advisor_think?: string;
  ask_model?: string;
  ask_think?: string;
  claude_guard_session_pct?: number;
  claude_guard_week_pct?: number;
  claude_guard_pause_unreadable?: boolean;
  discord_alerts_enabled?: boolean;
  discord_webhook_url?: string;
  earnings_reminder_enabled?: boolean;
  core_holdings?: string;
  investor_policy?: string;
  trade_slots_per_month?: string;
  trade_slots_reset_day?: string;
  conduct_min_trade_amount?: string;
  /** A supported currency; "" follows the base currency. */
  tax_currency?: string;
  /** "average" or "fifo"; "" = the default (average). */
  tax_method?: string;
}

export interface NewsArticle {
  id: number;
  ticker: string;
  url: string;
  title: string;
  source: string;
  published_at: string | null;
  fetched_at: string;
  // The opening of the scraped page text; the API never ships it whole.
  excerpt: string;
  // LLM sentiment — null until the article has been analyzed.
  sentiment: string | null;
  sentiment_score: number | null;
  sentiment_rationale: string | null;
  sentiment_model: string | null;
  analyzed_at: string | null;
}

export interface TickerSentiment {
  analyzed: number;
  bullish: number;
  bearish: number;
  neutral: number;
  avg_score: number;
  label: string;
}

export interface SentimentTrailPoint {
  date: string;
  label: string;
  avg_score: number;
}

/** Rollup + flip + freshness + snapshot trail — the Research sentiment block. */
export interface TickerSentimentDetail {
  rollup: TickerSentiment | null;
  flipped: boolean;
  prev_label: string | null;
  latest_news_at: string | null;
  articles_7d: number;
  trail: SentimentTrailPoint[];
}

export interface MoodFlip {
  ticker: string;
  date: string;
  from_label: string;
  to_label: string;
}

export interface MoodHistoryPoint {
  date: string;
  bullish: number;
  neutral: number;
  bearish: number;
  avg_score: number | null;
  market_score: number | null;
}

export interface MarketMood {
  label: string | null;
  avg_score: number | null;
  analyzed: number;
  flipped: boolean;
  prev_label: string | null;
  latest_news_at: string | null;
}

/** One tracked ticker on the News page's picker: its current rating. */
export interface MoodName {
  ticker: string;
  held: boolean;
  label: string | null;
  avg_score: number | null;
  flipped: boolean;
  articles_7d: number;
  latest_news_at: string | null;
}

/** Cross-universe sentiment gauge (holdings + watchlist; MARKET separate). */
/** The rated articles of the last seven days, counted. */
export interface MoodTally {
  articles: number;
  good: number;
  neutral: number;
  bad: number;
  /** The share of good articles minus the share of bad ones, -100..100. */
  net: number;
  tone: "good" | "fairly good" | "mixed" | "fairly bad" | "bad";
}

export interface MoodTrendPoint {
  date: string;
  yours: number | null;
  market: number | null;
}

export interface MoodReport {
  as_of: string;
  /** Null when the week had too few articles to say anything. */
  yours_week: MoodTally | null;
  market_week: MoodTally | null;
  trend: MoodTrendPoint[];
  tickers: number;
  bullish: number;
  neutral: number;
  bearish: number;
  unrated: number;
  avg_score: number | null;
  weighted_score: number | null;
  label: string | null;
  flips: MoodFlip[];
  market: MarketMood | null;
  history: MoodHistoryPoint[];
  names: MoodName[];
}

export interface NewsBrief {
  id: number;
  ticker: string;
  created_at: string;
  model: string;
  article_count: number;
  content: string; // markdown prose
}

export interface NewsResponse {
  // The newest `limit` articles; total / unanalyzed count every stored one
  // and the sentiment rollup covers them all.
  articles: NewsArticle[];
  total: number;
  unanalyzed: number;
  sentiment: TickerSentiment | null;
  // Deep-dive briefs, newest first (bounded history).
  briefs: NewsBrief[];
  // Integration state: the web-search and AI switches, and whether Claude
  // Code is installed on the server (llm_ready).
  web_enabled: boolean;
  llm_enabled: boolean;
  llm_ready: boolean;
}

export interface NewsRefreshResult {
  found: number;
  added: number;
  failed: number;
}

export interface NewsAnalyzeResult {
  analyzed: number;
  failed: number;
  remaining: number;
}

export interface SweepTicker {
  ticker: string;
  stage: string; // pending | fetch | analyze | deep_dive | done | error | stopped | paused
  found: number;
  added: number;
  analyzed: number;
  brief_written: boolean;
  deep_dive_skipped: boolean;
  error: string | null;
}

export interface NewsSweepStatus {
  running: boolean;
  state: string; // idle | running | done | stopped | paused_rate_limited | error
  started_at: string | null;
  finished_at: string | null;
  model: string;
  think: string;
  total: number;
  completed: number;
  workers: number; // internal width (1 = strict single-call)
  current_ticker: string | null;
  current_stage: string | null;
  throttled_until: string | null;
  message: string | null;
  tickers: SweepTicker[];
  // When articles were last fetched (DB-derived): counts sweeps, One Button
  // runs and per-ticker refreshes, and survives backend restarts.
  articles_fresh_at: string | null;
}

export interface AdvisorReport {
  id: number;
  kind: string; // "review" | "moves" | "journal" (pre-rework kinds relabeled)
  created_at: string;
  model: string;
  digest: string; // the data snapshot the model saw
  content: string; // markdown prose
}

/** A report in the list response: the digest (100k+ chars per report) stays
 * behind advisorReport(id); these digest_* fields summarize it per row. */
export interface AdvisorReportRow {
  id: number;
  kind: string; // "review" | "moves" | "journal" (pre-rework kinds relabeled)
  created_at: string;
  model: string;
  content: string | null; // markdown prose — null for older rows (fetched on demand)
  digest_as_of: string | null;
  digest_snapshot: string | null;
  digest_unpriced: string | null;
  /** What this report's bottom line changed against the previous report of
   * the same lens — moves rows only; null for other kinds, the lens's first
   * report, or a prose bottom line on either side. */
  diff: CallDiff | null;
}

/** One ticker whose call differs from the previous same-lens report's. */
export interface CallDiffItem {
  ticker: string;
  /** The newer line's action (added / changed / reversed) or the withdrawn
   * one's (stood_down / dropped). */
  action: string;
  change: "added" | "changed" | "stood_down" | "dropped" | "reversed" | string;
  note: string;
}

/** The machine-made changelog between consecutive Moves bottom lines,
 * compared by ticker from the deterministic parser (never the model). */
export interface CallDiff {
  prev_report_id: number;
  prev_created_at: string;
  items: CallDiffItem[];
  /** Commitments restated as they were. */
  unchanged: number;
  /** One line for the history picker. */
  summary: string;
}

export interface AdvisorResponse {
  reports: AdvisorReportRow[];
  llm_enabled: boolean;
  llm_ready: boolean;
}

/** A machine-sourced discovery candidate with its sourcing evidence. */
export type DismissReason = "cant_buy" | "weak_thesis" | "duplicate_theme" | "not_now";

export interface Candidate {
  id: number;
  ticker: string;
  name: string;
  source: string; // "gap" | "consequence"
  theme: string; // the gap it fills or the chain it rides
  thesis: string;
  evidence_url: string;
  evidence_title: string;
  // The deep-research pass's written case (chain, gap, numbers, bear case,
  // check-first) — null on legacy thin candidates from the old funnel. The
  // Discovery list (GET /api/discovery) leaves it out and says only
  // `has_rationale`; one candidate (GET /api/discovery/{id}), ?full=true and
  // the promote / dismiss answers carry it.
  rationale?: string | null;
  has_rationale?: boolean;
  last_price: number | null; // quote at discovery time
  currency: string;
  sector: string; // market-data sector, for grouping the pool
  // Hard facts captured at scan time (null on thin listings / older rows).
  market_cap: number | null;
  pe_ratio: number | null;
  dividend_yield_pct: number | null;
  week52_low: number | null;
  week52_high: number | null;
  status: string; // "new" | "promoted" | "dismissed"
  dismiss_reason: DismissReason | null;
  created_at: string;
  resolved_at: string | null;
}

/** One STANDING call the adviser holds — bottom-line commitments only
 * (buy/trim/exit), folded across reports: a re-affirmation bumps
 * times_affirmed on the same row, an opposite-side call resolves it
 * (reversed_at). Scored on read against the trade log and price store. */
export interface AdviceCall {
  id: number;
  report_id: number; // the report that FIRST made the call
  kind: string;
  created_at: string; // first made
  ticker: string;
  name: string | null; // company name — the look-alike ticker guard; null on legacy rows
  action: "buy" | "trim" | "exit" | string; // latest wording
  size_hint: string;
  rationale: string;
  price_at_call: number | null;
  currency: string;
  last_affirmed_at: string | null;
  times_affirmed: number;
  reversed_at: string | null;
  // The adviser stood the call down with an explicit bottom-line hold —
  // judged only while it stood, counted apart from ignored (like lapsed).
  superseded_at: string | null;
  horizon_date: string | null; // stated event date — shortens the judging window
  // "order" = a resting broker order backs the call — counted as acting,
  // excluded from both headline buckets until it fills or is cancelled.
  followed: "yes" | "partial" | "no" | "order" | string;
  status: "open" | "followed" | "reversed" | "expired" | "lapsed" | "superseded" | "declined" | string;
  // Set when the proposal lapsed: its own lens wrote 2 reports without a
  // re-pitch and no position was entered — judged only to that date.
  lapsed_on: string | null;
  // The close the return runs from (the last stored close before the call's
  // day — the same one price_at_call shows) and the close it runs to.
  basis_date: string | null;
  as_of: string | null;
  // The last day a trade still counts as following — 14 days from the most
  // recent affirmation, never past a stated event. The user's own deadline.
  act_by: string | null;
  // No order yet: the date its line waits for ("after the 2026-12-10 print")
  // and the first day a trade fits it; null when it can be done today.
  waits_for?: string | null;
  act_from?: string | null;
  // The line holds "only if …": to check before trading.
  conditional?: boolean;
  // The adviser's own line: its terms (dates, condition, money) and the
  // reason it closed with, "" when it gave none.
  terms?: string;
  reason?: string;
  ret_now_pct: number | null; // move while the call stood (latest close)
  ret_90_pct: number | null; // move over the first 90 days, once elapsed
  hit: boolean | null; // direction-aware: up after buy / down after trim/exit
  // Benchmark-relative second verdict: same windows minus the benchmark's
  // move — was the call better than just holding the market?
  excess_now_pct: number | null;
  excess_90_pct: number | null;
  hit_excess: boolean | null;
  // The single TA anchor the call's own wording stated ("toward sup 78.40"),
  // provenance-checked at extraction; null = the line stated none.
  level: number | null;
  // The investor declined the call (WP5): when and why, in their words.
  // status/outcome read "declined" unless a trade on the call's side
  // outranks it.
  declined_at: string | null;
  declined_reason: string;
  // --- the dispute (WP5b): a flag, never a status ---
  // The investor disputed the call: when, in their words, and — once a
  // Moves report answered under '## Investor disputes' — the paragraph,
  // the report that gave it and its stamp.
  disputed_at: string | null;
  dispute: string;
  dispute_answer: string;
  dispute_answered_report_id: number | null;
  dispute_answered_at: string | null;
  // What the answering report did with the call, read from the record:
  // kept | changed (re-sized) | stood_down | withdrawn; null unanswered.
  dispute_outcome: "kept" | "changed" | "stood_down" | "withdrawn" | string | null;
  // --- the review desk's verdict (WP4): what the latest CIO review said
  // about this open call — agree | dispute — with its line, report and
  // stamp; null when the latest review predates the call or skipped it.
  review_verdict: "agree" | "dispute" | string | null;
  review_verdict_text: string;
  review_report_id: number | null;
  reviewed_at: string | null;
  // The broker order behind the call (resting, or filled after being placed
  // in the window) — the Filled button links its transaction to exactly it.
  order_id: number | null;
  // Did the market trade at the anchor inside the follow window? Null when
  // the call carries no level.
  level_offered: boolean | null;
  // Follow window closed unacted AND the anchor never printed — own bucket,
  // out of ignored and the aligned averages (hit/returns still graded).
  never_offered: boolean;
  // How the line says the call is paid for ("cash", "MRK/HON exit
  // proceeds"), read from its own wording; "" when it states none.
  funding: string;
  // --- accountability (2026-09-06 review WP3) ---
  // The day the investor acted (first in-window trade on the call's side, a
  // filled order's fill day, a resting order's placing day); null unacted.
  acted_on: string | null;
  // The judged move with the direction folded in — what following was
  // (acted) or would have been (unacted) worth; an avoided fall is positive.
  aligned_pct: number | null;
  // Whose account the row sits on: acted · order · declined (the investor
  // said no, with a reason — its own bucket) · unacted (the cost of not
  // acting accrues here) · untriggered (anchor never printed) · withdrawn
  // (lapsed / stood down / reversed by the adviser).
  outcome: "acted" | "order" | "declined" | "unacted" | "untriggered" | "withdrawn" | string;
  // Untriggered rows: how far the market stayed from the anchor at its
  // closest approach, % of the level ("entry missed by 0.2%").
  level_gap_pct: number | null;
  // One dated sentence — how the call stands or resolved and what that was
  // worth, with its price basis. Computed on read, shown on the row and in
  // the Monday recap.
  note: string;
}

export interface ScorecardKindSummary {
  kind: string;
  calls: number;
  followed_pct: number | null;
  buy_calls: number;
  sell_calls: number;
  buy_scored: number; // of buy_calls, how many have a verdict yet
  sell_scored: number;
  buy_hits: number;
  sell_hits: number;
  buy_hit_rate: number | null; // hits over SCORED calls, not all calls
  sell_hit_rate: number | null;
  avg_buy_ret_pct: number | null;
  avg_sell_ret_pct: number | null;
}

/** The adviser's whole track record in a few numbers. The headline pair is
 * direction-ALIGNED (a sell-side call's avoided fall counts positive): what
 * following the advice was worth vs what the ignored advice would have been
 * worth. */
export interface ScorecardOverall {
  calls: number;
  open_calls: number;
  followed_calls: number; // yes + partial
  ignored_calls: number;
  // Buy proposals the adviser itself abandoned (no re-pitch) — counted
  // apart so they don't pollute the ignored bucket.
  lapsed_calls: number;
  // Stood down by an explicit later hold — same walked-away bookkeeping.
  superseded_calls: number;
  // Anchor level never printed inside the follow window — the setup didn't
  // trigger, so not acting isn't ignoring; excluded from that bucket.
  never_offered_calls: number;
  scored: number; // calls with a verdict
  hits: number;
  hit_rate: number | null;
  followed_avg_aligned_pct: number | null;
  ignored_avg_aligned_pct: number | null;
  // Benchmark-relative rollup: hit_rate answers "right direction?",
  // hit_rate_excess answers "beat just holding the benchmark?".
  benchmark: string;
  as_of: string | null; // the newest close any row's return runs to
  scored_excess: number;
  hits_excess: number;
  hit_rate_excess: number | null;
  // --- the accountability pair (2026-09-06 review WP3) ---
  record_since: string | null; // the first call on record (sample caveat)
  acting_since: string | null; // the first followed call
  // Every unacted call whose setup triggered — inside its window, window
  // closed or expired (never-offered anchors and withdrawn calls are out):
  // their aligned average (positive = following would have helped = the
  // cost of not acting so far), how many, how many still open, since when.
  not_acting_calls: number;
  not_acting_open_calls: number;
  not_acting_avg_aligned_pct: number | null;
  not_acting_since: string | null;
  // --- the decided-against bucket (WP5) ---
  // Calls the investor DECLINED with a reason: the same aligned average
  // (positive = following would have helped = what declining has cost so
  // far), how many, since when.
  declined_calls: number;
  declined_avg_aligned_pct: number | null;
  declined_since: string | null;
  // --- accountability both ways (WP5b) ---
  // Disputes on record, how many the Moves desk answered, and how many of
  // those answers changed the call (re-sized, stood down or withdrew it).
  disputes_raised: number;
  disputes_answered: number;
  disputes_changed: number;
}

/** Advise the adviser (WP5b): one dated note from the investor — on one
 * name or on the portfolio — that rides the INVESTOR NOTES section of
 * every lens digest until that lens acknowledged it (a standing note rides
 * every time until archived). */
export interface InvestorNote {
  id: number;
  created_at: string;
  ticker: string | null;
  text: string;
  standing: boolean;
  // The FIRST report whose digest carried the note, and its lens; every
  // lens that has carried it since.
  acknowledged_report_id: number | null;
  acknowledged_at: string | null;
  acknowledged_kind: string | null;
  acknowledged_kinds: string[];
  archived_at: string | null;
  // For a note on one name or on a theme, what the acknowledging reports
  // did about it (on the ticker, or on any member of the theme), from the
  // call record: opened | affirmed | none; null unacknowledged or
  // portfolio-level.
  call_outcome: "opened" | "affirmed" | "none" | string | null;
  /** A note on one of the investor's themes (2026-11-02): the theme's id,
   * and its name and colour slot — null once the theme is deleted. */
  theme_id?: number | null;
  theme_name?: string | null;
  theme_color?: number | null;
}

export interface InvestorNotesResponse {
  /** Open notes newest first, then the archived ones. */
  notes: InvestorNote[];
}

/** GET /api/advisor/material — would the One Button run each lens now?
 * `material` is the reason it would; null means it would skip, and `note`
 * is the skip's own wording. */
export interface LensMaterial {
  kind: string;
  material: string | null;
  note: string;
}

export interface MaterialResponse {
  lenses: LensMaterial[];
  /** Markets are closed today — a run is the plan for the next session. */
  weekend: boolean;
}

/** The cached quote behind a Today-table row. */
export interface TodayQuote {
  price: number | null;
  currency: string;
  day_change_pct: number | null;
  /** "pre" | "post" when the price is an extended-hours print. */
  extended: string | null;
  /** % move from the current price to the anchor (positive = above). */
  to_level_pct: number | null;
  /** The position behind a sell-side call — shares held and portfolio
   * weight — for the order ticket; null when the name is not held. */
  held_qty: number | null;
  weight_pct: number | null;
}

/** GET /api/advisor/today — the call registry's live face: every OPEN
 * standing call, most urgent first, exactly the rows the Scorecard's Open
 * list and the Calendar render, plus one cached quote per name. */
export interface TodayResponse {
  calls: AdviceCall[];
  quotes: Record<string, TodayQuote>;
  as_of: string | null;
  /** All-time rows on record — 0 means the book never opened. */
  calls_total: number;
  remaining_unextracted: number;
  /** The free-trade counter (null until a budget is set in Settings). */
  trade_slots: TradeSlots | null;
  /** The next deposit and what it is earmarked for (null without a plan). */
  next_cash: NextCash | null;
}

/** A buy-side open call the next deposit is earmarked for, most urgent first. */
export interface Earmark {
  call_id: number;
  ticker: string;
  size_hint: string;
  act_by: string | null;
  waits_for?: string | null;
  act_from?: string | null;
  funding: string;
}

/** New-cash earmarking (WP6): the Goal page's deposit plan — planned,
 * still due this month, behind over the window — and the buy-side calls
 * waiting for it. */
export interface NextCash {
  planned_monthly: number;
  this_month_net: number;
  this_month_remaining: number;
  shortfall: number | null;
  monthly_gap: number | null;
  window_months: number;
  currency: string;
  earmarks: Earmark[];
}

/** One holding's playbook line (WP6): stance · level that would change it ·
 * next dated event · last reviewed · the open call's deadline. */
export interface PlaybookRow {
  ticker: string;
  name: string;
  weight_pct: number | null;
  stance: "add" | "trim" | "exit" | "hold" | "watch" | string | null;
  stance_text: string;
  stance_report_id: number | null;
  stance_at: string | null;
  level_kind: "anchor" | "invalidation" | "zone" | string | null;
  level: number | null;
  zone_high: number | null;
  next_event: string | null;
  next_event_date: string | null;
  last_review_kind: string | null;
  last_review_at: string | null;
  open_call_id: number | null;
  open_call_action: string | null;
  act_by: string | null;
  waits_for?: string | null;
  act_from?: string | null;
}

export interface PlaybookResponse {
  rows: PlaybookRow[];
  moves_report_id: number | null;
  moves_at: string | null;
}

export interface ConductCheck {
  key: "round_trip" | "small_adds" | "chasing" | "disposition" | "churn" | "fee_drag" | string;
  label: string;
  level: "ok" | "notice" | "warn" | string;
  detail: string;
  tickers: string[];
}

/** The journal's conduct audit as live checks over the last window of the
 * trade log (WP6), plus what the next trade on each name would trigger. */
export interface ConductReport {
  window_days: number;
  since: string;
  trades: number;
  currency: string;
  min_trade_amount: number | null;
  checks: ConductCheck[];
  next_trade_flags: Record<string, string[]>;
}

/** One day of the two books (WP6 shadow book), TWR indexed to 100 at
 * inception: the real portfolio, the book that followed every call, the
 * benchmark. */
export interface ShadowPoint {
  date: string;
  portfolio: number;
  shadow: number | null;
  benchmark: number | null;
}

export interface ShadowApplied {
  call_id: number;
  ticker: string;
  action: string;
  day: string;
  quantity: number;
  price: number;
  currency: string;
  size_hint: string;
}

export interface ShadowSkipped {
  call_id: number;
  ticker: string;
  action: string;
  reason: string;
}

export interface ShadowBookResponse {
  points: ShadowPoint[];
  applied: ShadowApplied[];
  skipped: ShadowSkipped[];
  since: string | null;
  actual_pct: number | null;
  shadow_pct: number | null;
  benchmark_pct: number | null;
  benchmark: string;
  calls: number;
  summary: string;
}

export interface ScorecardResponse {
  calls: AdviceCall[];
  summary: ScorecardKindSummary[];
  overall: ScorecardOverall | null;
  remaining_unextracted: number;
}
/** One thing that happened to a call inside the recap week. */
export interface RecapItem {
  call_id: number;
  ticker: string;
  name: string | null;
  action: string;
  event:
    | "opened"
    | "followed"
    | "order_placed"
    | "declined"
    | "lapsed"
    | "stood_down"
    | "reversed"
    | "window_closed"
    | "expired"
    | string;
  day: string;
  status: string;
  aligned_pct: number | null;
  note: string;
}
/** The Monday recap (2026-09-06 review WP3): one Monday-to-Sunday week of
 * call events with their notes, plus where the record stands. */
export interface RecapResponse {
  week_start: string;
  week_end: string;
  generated_on: string;
  counts: Record<string, number>;
  items: RecapItem[];
  open_calls: number;
  unacted_open_calls: number;
  unacted_open_avg_aligned_pct: number | null;
  acting_calls: number;
  acting_avg_aligned_pct: number | null;
  acting_since: string | null;
  not_acting_calls: number;
  not_acting_avg_aligned_pct: number | null;
  as_of: string | null;
  calls_total: number;
  summary: string;
}

/** Live progress of the scorecard's background extraction backfill — the
 * job runs server-side (it survives the page and the phone going away);
 * poll extractStatus() while running is true. */
export interface ExtractStatus {
  running: boolean;
  state: "idle" | "running" | "done" | "stopped" | "error" | string;
  total: number; // reports planned for this run
  done: number; // reports extracted so far this run
  new_calls: number;
  remaining_unextracted: number; // global backlog, live-updated
  message: string | null;
  started_at: string | null;
  finished_at: string | null;
  stop_requested: boolean;
}

/** Live view of one pending candidate (GET /api/discovery/quotes — split from
 * the pool GET so a big pool renders before its slow market fetch). */
export interface CandidateQuote {
  id: number;
  ticker: string;
  live_price: number;
  since_discovery_pct: number | null;
}

export interface DiscoveryResponse {
  candidates: Candidate[];
  web_enabled: boolean;
  llm_enabled: boolean;
  llm_ready: boolean;
}

export interface DiscoveryRunResult {
  queries: number;
  proposed: number; // triage picks before the known/duplicate filter
  skipped_known: number;
  shortlisted: number; // research slots filled (angles interleaved, capped)
  researched: number; // finalists whose deep-research rationale succeeded
  dropped_invalid: number;
  added: number;
}

/** Per-step progress inside a One Button run. */
export interface OrchestratorStep {
  key: string; // sweep | brief | discovery | review | moves | journal
  label: string;
  status: string; // pending | running | done | error | skipped
  // Success summary — or, on a skipped skip-aware step, the reason
  // ("Nothing material since …"); null on stop-path skips.
  detail: string | null;
  error: string | null;
}

/** One stored daily brief — broad tape + owned sectors, prose. */
export interface DailyBrief {
  id: number;
  date: string;
  created_at: string;
  model: string;
  content: string; // markdown prose
}

export interface DailyBriefResponse {
  brief: DailyBrief | null;
  dates: string[]; // days with a stored brief, newest first
  llm_enabled: boolean;
  llm_ready: boolean;
}

export interface OrchestratorStatus {
  running: boolean;
  state: string; // idle | running | done | done_with_warnings | stopped | error
  // A stop was requested but the run hasn't ended yet (in-flight step still
  // finishing). Optional: older backend snapshots omit it.
  stop_requested?: boolean;
  started_at: string | null;
  finished_at: string | null;
  current_step: string | null;
  message: string | null;
  workers: number; // internal width (1 = strict single-call)
  steps: OrchestratorStep[];
  sweep_completed: number;
  sweep_total: number;
  sweep_ticker: string | null; // joined in-flight tickers ("A, B, C")
  // Attached when idle: the persisted outcome of the most recent completed
  // run — survives backend restarts. Optional: older backends omit it.
  last_run?: OrchestratorLastRun | null;
}

/** The most recent completed One Button run, persisted server-side so the
 * panel can say when it last ran and how each step ended. */
export interface OrchestratorLastRun {
  state: string; // done | done_with_warnings | stopped | error
  message: string | null;
  started_at: string | null;
  finished_at: string | null;
  workers: number;
  steps: OrchestratorStep[];
}

export interface PerformancePoint {
  date: string;
  portfolio: number;
  benchmark: number | null;
}

export interface DataStatus {
  /** "<short commit> <ISO date>" as deployed, "dev" on a dev checkout. */
  version: string;
  /** When the server process started (ISO, with offset). */
  started_at: string;
  quote_ttl_seconds: number;
  history_ttl_seconds: number;
  info_ttl_seconds: number;
  last_quote_fetch: string | null;
  last_history_fetch: string | null;
  last_info_fetch: string | null;
  /** The 15-minute background price refresh. */
  last_background_refresh: string | null;
  /** Day (YYYY-MM-DD) of the newest daily snapshot / nightly backup. */
  last_snapshot: string | null;
  last_backup: string | null;
  /** Size of that nightly backup file. */
  last_backup_bytes: number | null;
  /** The daily read of each holding's dividends and splits (stage 9): when
   * a history was last read, and the tickers whose last read failed.
   * Optional: an older backend has neither. */
  last_dividend_check?: string | null;
  dividend_check_failed?: string[];
  last_alert_check: string | null;
  /** The last Discord push that got through, and the error of the last one
   * that did not (null once a push succeeds). */
  last_alert_push: string | null;
  alert_push_error: string | null;
  price_store_rows: number;
  // Last date (ISO) of the Calendar's static macro table.
  macro_calendar_ends: string;
  // Label of the LLM task holding the app-wide gate ("an advisor answer",
  // "a One Button run", …), or null when idle.
  llm_busy: string | null;
  server_time: string;
}

export interface KnownTickers {
  holdings: string[];
  watchlist: string[];
}

export interface Quote {
  ticker: string;
  price: number | null;
  currency: string;
  name: string;
}

/** What a share closed at on a past day, to prefill a trade of that day. */
export interface PastClose {
  ticker: string;
  /** The session the close is from: the one before, for a weekend or holiday. */
  day: string | null;
  price: number | null;
  currency: string;
  /** Later splits this price is from before of ("10-for-1"), and those the
   * book already includes, so that the price does too. */
  before_splits: string[];
  after_splits: string[];
}

export interface HistoryPoint {
  date: string;
  value: number;
  cost_basis: number;
  benchmark: number | null;
  /** Cumulative net deposits − withdrawals in base; null = line absent. */
  net_deposited: number | null;
}

// ---- Share card ----

export type SharePeriod = "1m" | "ytd" | "1y" | "max";

export interface SharePoint {
  date: string;
  you: number; // TWR index, 100 at the period anchor
  bench: number | null;
}

export interface ShareSector {
  name: string;
  weight_pct: number;
  move_pp: number | null;
}

export interface ShareBucket {
  label: string; // "Jan" / "W32" / "2026"
  you_pct: number; // the slice's own return, %
  bench_pct: number | null;
}

// The percent tier's template must consume ONLY these fields — the euro
// fields on ShareCardData below never reach it (that's the redaction).
export interface SharePercent {
  base_currency: string;
  benchmark: string;
  period: SharePeriod;
  period_label: string;
  since: string;
  as_of: string;
  twr_pct: number;
  bench_pct: number | null;
  mwr_pct: number | null; // money-weighted twin (XIRR); a ratio, so %-tier safe
  mwr_annualized: boolean;
  series: SharePoint[];
  sectors: ShareSector[];
  /** Calendar slices chaining to the headline figures; ratios only. */
  buckets: ShareBucket[];
  bucket_unit: "week" | "month" | "year";
}

export interface ShareCardData extends SharePercent {
  total_value: number;
  period_pnl: number;
  dividends: number;
  fees: number;
  best_day: { date: string; amount: number } | null;
  worst_day: { date: string; amount: number } | null;
  holdings: { ticker: string; value: number }[];
}

/** The entry discipline as numbers (2026-09-06 review, U12): the buy zone
 * [low, high], the invalidation level and the next dated catalyst. */
export interface WatchlistZone {
  zone_low: number | null;
  zone_high: number | null;
  invalidation: number | null;
  next_event: string;
  next_event_date: string | null;
}

export interface WatchlistItem extends WatchlistZone {
  id: number;
  ticker: string;
  target_price: number | null;
  notes: string;
  added_at: string;
}

/** PATCH /api/watchlist/{id}: omitted fields stay; an explicit null clears
 * the target, the zone (both ends together), the invalidation or the date. */
export type WatchlistPatch = Partial<WatchlistZone> & {
  target_price?: number | null;
  notes?: string;
};

/** GET /api/search/check, asked before a trade is saved. */
export interface SymbolCheck {
  ticker: string;
  known: boolean | null;
  suggestions: SymbolMatch[];
}

export interface WatchlistRow extends WatchlistZone {
  id: number;
  ticker: string;
  name: string;
  /** The zone's live read against the price: inside it, the % move to
   * its nearest edge (negative = the zone sits below the price), and
   * whether the invalidation is breached. Null when unpriced or unset. */
  in_zone: boolean | null;
  to_zone_pct: number | null;
  invalidated: boolean | null;
  currency: string;
  price: number | null;
  /** Same semantics as Holding.last_close/session/extended. */
  last_close: number | null;
  session: string | null;
  extended?: "pre" | "post" | null;
  day_change_pct: number | null;
  target_price: number | null;
  to_target_pct: number | null;
  // The "notify at target" bell: the linked alert, all null when not armed.
  alert_id: number | null;
  alert_rule: AlertRule | null;
  alert_triggered_at: string | null;
  /** The buy zone's bell: an alert at the zone's top, null when not set. */
  zone_alert_id: number | null;
  zone_alert_triggered_at: string | null;
  rsi14: number | null;
  trend: "up" | "down" | null;
  vs_sma200_pct: number | null;
  // Next known report date (YYYY-MM-DD) from the earnings-calendar cache;
  // null when unknown (no key, EU listing, nothing scheduled yet).
  next_earnings: string | null;
  notes: string;
  // News-sweep material (null/0/false until articles are stored & analyzed).
  sentiment_label: string | null;
  sentiment_avg: number | null;
  sentiment_analyzed: number;
  latest_news_at: string | null;
  articles_7d: number;
  prev_sentiment_label: string | null;
  sentiment_flipped: boolean;
  latest_brief_at: string | null;
}

export type AlertRule =
  | "PRICE_ABOVE"
  | "PRICE_BELOW"
  | "DAY_GAIN"
  | "DAY_LOSS"
  | "COST_ABOVE"
  | "COST_BELOW";

export interface Alert {
  id: number;
  ticker: string;
  rule: AlertRule;
  /** Price level for PRICE_* rules (quote currency, GBP not pence);
   * positive percent magnitude for DAY_* and COST_* rules (COST_*: the
   * percent away from the position's average cost). */
  threshold: number;
  notes: string;
  created_at: string;
  triggered_at: string | null;
  triggered_price: number | null;
  seen_at: string | null;
  /** Day-move rules only: fires again at the next session after firing. */
  repeat: boolean;
  /** Judged on regular-session data only (no pre-market / after-hours prints). */
  session_only: boolean;
  /** Non-null when this alert is the armed bell for a watchlist target
   * (server-managed: it follows target edits and dies with the target). */
  watchlist_item_id: number | null;
  /** Non-null when this alert watches an advisor call's anchor level —
   * created and retired by the scorecard's alert sync, not by hand. */
  advice_call_id: number | null;
}

export interface AlertRow extends Alert {
  name: string;
  currency: string;
  price: number | null;
  day_change_pct: number | null;
  /** % move from the current price to the threshold (armed price rules only). */
  to_trigger_pct: number | null;
  /** COST_* rules only (null on the others): whether the ticker is held now,
   * its average cost and the price the rule triggers at, in `currency`. */
  held: boolean | null;
  avg_cost: number | null;
  trigger_price: number | null;
}

export interface TriggeredAlert {
  id: number;
  ticker: string;
  rule: AlertRule;
  threshold: number;
  triggered_price: number | null;
  currency: string;
  triggered_at: string;
}

export interface AlertSummary {
  armed: number;
  triggered: number;
  unseen: number;
  latest: TriggeredAlert[];
}

export interface Signal {
  signal: string;
  tone: "bullish" | "bearish" | "neutral";
  detail: string;
}

// A horizontal support/resistance zone from swing-point clustering.
export interface SrLevel {
  level: number;
  touches: number;
  last_touch: string; // ISO date of the most recent swing in the zone
  distance_pct: number; // vs current price; negative = below (support side)
}

export interface Analysis {
  ticker: string;
  dates: string[];
  candles: [number, number, number, number][]; // [open, close, low, high]
  volume: number[];
  sma20: (number | null)[];
  sma50: (number | null)[];
  sma200: (number | null)[];
  bb_upper: (number | null)[];
  bb_lower: (number | null)[];
  rsi14: (number | null)[];
  macd: (number | null)[];
  macd_signal: (number | null)[];
  macd_hist: (number | null)[];
  signals: Signal[];
  overall: "bullish" | "bearish" | "neutral";
  support: SrLevel[]; // nearest-first, up to 3
  resistance: SrLevel[]; // nearest-first, up to 3
  /** Live quote for the summary header (watchlist-consistent, pence
   * normalized); price null when the quote fetch came up empty. */
  quote?: {
    currency: string;
    price: number | null;
    day_change_pct: number | null;
    close: number | null;
    session: string | null;
  };
}

export interface ScoreCheck {
  check: string;
  passed: boolean | null;
  detail: string;
}

export interface ScoreBucket {
  name: string;
  score: number | null;
  checks: ScoreCheck[];
}

export interface Insights {
  ticker: string;
  fundamentals: Record<string, string | number | null>;
  analyst: {
    recommendation: string | null;
    analyst_count: number | null;
    target_low: number | null;
    target_mean: number | null;
    target_high: number | null;
    current_price: number | null;
  };
  score: { ticker: string; total: number | null; buckets: ScoreBucket[] };
  news: { title: string; publisher: string | null; link: string | null; published: string | null }[];
}

export interface ImportRow {
  ticker: string;
  type: TxType;
  date: string;
  quantity: number;
  price: number;
  fees: number;
  currency: string;
}

export interface ImportPreview {
  transactions: ImportRow[];
  counts: Record<string, number>;
  cash_flow_count: number;
  warnings: string[];
  suggested_mapping: Record<string, string>;
}

export interface ImportResult {
  imported: number;
  skipped_duplicates: number;
  imported_cash_flows: number;
  skipped_duplicate_flows: number;
  warnings: string[];
}

export interface RiskMetrics {
  sample_days: number;
  period_return_pct: number | null;
  annualized_return_pct: number | null;
  annualized_volatility_pct: number | null;
  sharpe: number | null;
  max_drawdown_pct: number | null;
  beta: number | null;
  correlation: number | null;
  best_day_pct: number | null;
  worst_day_pct: number | null;
  risk_free_rate_pct: number;
  benchmark: string;
}

/** One of the investor's themes (2026-11-01): a named cross-sector
 * grouping with an optional cap on its share of the book. A ticker is in
 * at most one theme. `color` is a slot in THEME_COLORS (format.ts). */
export interface Theme {
  id: number;
  name: string;
  cap_pct: number | null;
  color: number;
  tickers: string[];
}

/** One ticker's share of a period's time-weighted return (stage 10, E3). */
export interface ContributionRow {
  ticker: string;
  contribution_pp: number;
}

export interface ContributionReport {
  base_currency: string;
  /** The close the window measures from (the chart's first point). */
  anchor: string | null;
  as_of: string | null;
  /** The window's time-weighted return, equal to the chart's. null: nothing measurable. */
  twr_pct: number | null;
  sum_pp: number;
  /** Biggest gain first; closed positions and dividends included. */
  contributions: ContributionRow[];
  /** No price history: outside the return, so outside this. */
  unpriced: string[];
}

export interface DepositName {
  ticker: string;
  weight_pct: number;
}

export interface DepositTheme {
  id: number | null;
  name: string;
  color: number;
  cap_pct: number | null;
  before_pct: number;
  after_pct: number;
  amount: number;
  names: DepositName[];
  unpriced: string[];
}

/** Stage 10, E6: arithmetic from the caps, not advice. */
export interface DepositSplit {
  base_currency: string;
  amount: number;
  total_before: number;
  total_after: number;
  has_caps: boolean;
  themes: DepositTheme[];
  leftover: number;
}

/** A theme as the risk report measures it. */
export interface ThemeExposure {
  id: number;
  name: string;
  color: number;
  pct: number;
  cap_pct: number | null;
  /** Held, priced members, weight-desc. */
  tickers: string[];
  /** Held members with no live quote right now — excluded from pct. */
  unpriced: string[];
  /** Members matching neither a holding nor a watchlist row. */
  unmatched: string[];
}

export interface RiskReport {
  metrics: RiskMetrics;
  drawdown: { date: string; dd_pct: number }[];
  weights: { ticker: string; name: string; weight_pct: number; sector: string; currency: string }[];
  sectors: { label: string; pct: number }[];
  currencies: { label: string; pct: number }[];
  /** The investor's themes measured against their caps, largest share
   * first; [] when no theme exists. */
  themes: ThemeExposure[];
  /** Held, priced positions in no theme, weight-desc ([] without themes). */
  unthemed: string[];
  unthemed_pct: number;
  hhi: number | null;
  effective_positions: number | null;
  flags: { level: "warn" | "info"; text: string }[];
}

export interface CashFlow {
  id: number;
  date: string;
  amount: number;
  currency: string;
  notes: string;
  /** deposit, withdrawal, interest, reward or exchange. Only the first two
   * are money put in or taken out. */
  kind: string;
  /** The two rows of an exchange share one. */
  pair_id: number | null;
}

export interface CashFlowEdit {
  date: string;
  amount: number;
  currency: string;
  notes: string;
  kind?: string;
  /** An exchange: the other side's new amount (it keeps its sign). */
  partner_amount?: number;
}

/** A withdrawal and a deposit in two currencies on one date: maybe an exchange. */
export interface PairCandidate {
  date: string;
  withdrawal_id: number;
  withdrawal_amount: number;
  withdrawal_currency: string;
  deposit_id: number;
  deposit_amount: number;
  deposit_currency: string;
  /** How far apart the two amounts are at that day's stored FX closes, in %
   * of the withdrawal; null when a rate is not stored. */
  differs_pct?: number | null;
}

/** What a base-currency change would not convert (the goal's target, the
 * monthly plan, the conduct minimum), for the confirmation. */
export interface BaseCurrencyImpact {
  base_currency: string;
  items: { key: string; label: string; value: number }[];
}

export interface GoalEta {
  months: number | null;
  date: string | null;
  years: number | null;
}

/** The plan as it stood when it was set (2026-09-14): the anchor that
 * plan vs actual measures against. */
export interface GoalPlan {
  id: number;
  /** The day the plan runs from (its start) — and the day it was set. */
  anchored_on: string;
  set_on: string;
  wealth: number;
  /** The current contribution — the schedule's last step. */
  contribution: number;
  /** The contribution schedule from the start (2026-09-14 evening): each
   * step's first day and monthly amount, the last being the current one. */
  schedule: { from: string; monthly: number }[];
  expected_return_pct: number;
  target_amount: number;
  target_date: string | null;
  plan_source: string;
  /** Where the plan's own path reaches the target, counted from its start. */
  eta_months: number | null;
  eta_date: string | null;
}

/** One month's forecast as it was logged. */
export interface GoalEtaLogRow {
  month: string;
  logged_on: string;
  /** The base currency when it was logged, which the figures are in. */
  currency: string;
  wealth: number;
  target_amount: number;
  planned_monthly: number | null;
  pace_monthly: number | null;
  eta_plan_months: number | null;
  eta_plan_date: string | null;
  eta_pace_months: number | null;
  eta_pace_date: string | null;
}

/** GET /api/goal/track: daily actual wealth since the plan's anchor against
 * the plan's path, the path drawn on past today (actual null there). */
export interface GoalTrackResponse {
  plan: GoalPlan | null;
  /** Local datetimes; plan is null before the anchor, actual null after now. */
  points: { date: string; actual: number | null; plan: number | null }[];
}

export interface GoalReport {
  base_currency: string;
  /** The currency the goal's numbers were set in (null before a goal exists)
   * and whether the base has moved off it. */
  currency?: { goal: string | null; mismatch: boolean };
  config: {
    target_amount: number | null;
    /** "YYYY-MM" (2026-09-14): the page computes the contribution the date
     * needs and tracks it as the schedule's step in force today. */
    target_date: string | null;
    /** The contribution schedule as typed (2026-09-15): steps of (from,
     * monthly) in date order, the first step's day the plan's start; []
     * without a plan. In date mode the step in force today is computed,
     * its typed amount kept for when the date is cleared. */
    schedule: { from: string; monthly: number }[];
    expected_return_pct: number;
    /** Yearly inflation in percent (stage 11, E5). Absent while the setting
     * is empty: the page is then exactly what it was. A set 0 is on. */
    inflation_pct?: number;
  };
  /** The effective start: the first step's day, else the first deposit, else today. */
  plan_start: string;
  /** The plan's schedule from that start — each step's first day and
   * monthly amount (the step in force at the target date's amount in date
   * mode); null without a plan. */
  schedule: { from: string; monthly: number }[] | null;
  current_value: number;
  /** Derived uninvested cash in base currency; null when not derivable. */
  cash_total: number | null;
  /** broker_wealth + the outside assets and debts (stage 11, E4) — what
   * progress compares against. */
  total_wealth: number;
  /** The broker's holdings + cash: what the Dashboard and the advisor see. */
  broker_wealth: number;
  /** Assets and debts outside the broker: the signed total (debts negative),
   * each line, and the names left out for want of an FX rate. */
  outside: OtherAssetsReport;
  unpriced_count: number;
  invested_pnl: number | null;
  /** Vest value of every RSU grant, in base currency (0 without any) — the
   * slice of invested_pnl that is compensation rather than market return.
   * Optional until the backend ships it. */
  rsu_vest_value?: number;
  cash_flows: {
    count: number;
    deposited: number;
    withdrawn: number;
    net: number;
    first_date: string | null;
    /** Completed calendar months since the first flow (0 while that is
     * this month) — the average below runs over them, never the
     * half-finished current month (2026-09-14). */
    months_active: number | null;
    avg_monthly_net: number | null;
  };
  assumed_monthly_contribution: number;
  /** Where the plan the page projects and tracks comes from: a typed
   * monthly amount, the target date's required amount, or the observed
   * savings rate when neither is set. */
  plan_source: "monthly" | "target_date" | "observed";
  /** Your pace (2026-09-15): today's cadence at your deposits relative to
   * the plan (`ratio`, over the completed months since its start), or the
   * average net deposit per completed month when no plan month can be
   * judged (ratio null); null without a completed month. */
  pace: { monthly: number; ratio: number | null } | null;
  /** The inverse question: the level monthly contribution the target date
   * needs from today's wealth at the expected return; null without a date.
   * `monthly` is null when the planned steps leave no month to add to and
   * don't reach the target: `shortfall` is what is missing at the date. */
  required: {
    date: string;
    months: number;
    monthly: number | null;
    shortfall?: number;
    target_at_date?: number;
  } | null;
  /** With an inflation rate set (E5): the target in today's money, the
   * amount it comes to at the ETA, and the horizon the search stopped at. */
  inflation?: {
    rate_pct: number;
    target_today: number;
    eta_months: number | null;
    years_to_eta: number | null;
    target_at_eta: number | null;
    horizon_months: number;
  };
  progress_pct: number | null;
  /** True once total wealth is at or above the target (2026-09-14). */
  reached: boolean;
  /** The book's own money-weighted return (the Dashboard's XIRR tile), to
   * read beside the assumed rate; null when unpriced or held under a day. */
  realized_return: { pct: number; annualized: boolean; since: string | null } | null;
  projections: {
    month: string;
    conservative: number;
    expected: number;
    optimistic: number;
    /** The curve at your pace — the plan's amounts at pace.ratio, else the
     * flat average since the first deposit; null without one. */
    pace: number | null;
    /** The curve at that pace and the book's realized annualized return —
     * only once a year of priced history exists; null before. */
    realized: number | null;
    /** With inflation set: the target in that month's money, and the factor
     * that turns that month's figure into today's money (real = nominal x it). */
    target?: number;
    deflator?: number;
  }[];
  eta: Record<string, GoalEta>;
  /** The next round mark short of the target (2026-09-14) — or the target
   * itself when no round mark sits between — dated at the plan's pace and
   * at the average pace; null once the target is reached. */
  milestone: {
    amount: number;
    is_target: boolean;
    progress_pct: number;
    eta_plan: GoalEta;
    eta_pace: GoalEta | null;
    pace_monthly: number | null;
    pace_ratio: number | null;
  } | null;
  /** Planned vs actual deposit pace over the recent completed months; null
   * unless a target and a monthly contribution are both set. Pace fields are
   * null while the flow history is younger than one completed month. */
  plan_tracking: {
    planned_monthly: number;
    window_months: number;
    this_month_net: number;
    /** This month's amount at the cadence in force (pro-rated by days
     * around a change or the plan's start), and what is left of it. */
    this_month_planned: number;
    this_month_remaining: number;
    /** The plan's average amount over the window months — the banner's
     * comparison figure; equals planned_monthly unless the cadence changed. */
    window_planned_monthly: number | null;
    actual_monthly: number | null;
    monthly_gap: number | null;
    shortfall: number | null;
    on_plan: boolean | null;
    eta_planned: GoalEta;
    /** Today's cadence at your deposits relative to the plan (pace_ratio,
     * 2026-09-15) — the pace eta_actual runs at — or the average net deposit
     * per completed month when no plan month can be judged (the 3-month
     * figure above drives the banner and the catch-up only). */
    pace_monthly: number | null;
    pace_ratio: number | null;
    eta_actual: GoalEta | null;
    slip_months: number | null;
  } | null;
  /** The plan in force as it stood when set (one row, replaced on change);
   * null without a plan. */
  plan: GoalPlan | null;
  /** Plan vs actual as of today, against `plan`: what it expected by now,
   * what there is, the gap split into deposits and the rest (the market). */
  track: {
    months_elapsed: number;
    planned_now: number;
    actual: number;
    gap: number;
    gap_pct: number | null;
    planned_deposits: number;
    deposits_since: number;
    deposit_gap: number;
    return_gap: number;
    /** How much the outside assets and debts moved since the plan's start:
     * wealth that is neither a deposit nor a return. */
    outside_change: number;
  } | null;
  /** One row per calendar month: what the page forecast then. */
  eta_log: GoalEtaLogRow[];
}

export type OtherAssetKind = "savings" | "pension" | "property" | "other" | "debt";

export interface OtherAssetValueRow {
  id: number;
  date: string;
  /** In the asset's own currency, always positive (a debt's is the amount owed). */
  value: number;
}

export interface OtherAssetRow {
  id: number;
  name: string;
  kind: OtherAssetKind;
  currency: string;
  /** The latest value on or before today; null when none yet. */
  latest: { date: string; value: number } | null;
  values: OtherAssetValueRow[];
  /** Signed, in the base currency at today's rate (a debt is negative); null
   * without a value or without an FX rate. */
  base_value: number | null;
}

/** Assets and debts outside the broker (stage 11, E4). */
export interface OtherAssetsReport {
  total: number;
  count: number;
  assets: OtherAssetRow[];
  /** Names counted at nothing because their currency has no stored rate. */
  unconverted: string[];
}

export interface OtherAssetsList extends OtherAssetsReport {
  kinds: OtherAssetKind[];
}

/** Error from a non-2xx API response: the server's detail text plus the HTTP
 * status, so callers can branch on the code (409 = the LLM gate is busy)
 * without string-matching the message. */
export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) throw await apiError(res);
  if (res.status === 204) return undefined as T;
  return res.json();
}

/** DELETE a path with the same headers `request` sends. `keepalive` lets the
 * request outlive the page (pagehide, tab hidden): the browser finishes it
 * after the page is gone (F6, delete with undo). */
export async function sendDelete(path: string, keepalive = false): Promise<void> {
  const res = await fetch(path, {
    method: "DELETE",
    headers: { "Content-Type": "application/json" },
    keepalive,
  });
  if (!res.ok) throw await apiError(res);
}

/** The ApiError for a failed response: FastAPI's `detail` when there is one. */
async function apiError(res: Response): Promise<ApiError> {
  // statusText is empty over HTTP/2 (prod is served via tailscale), so don't
  // rely on it for the fallback.
  let detail = res.statusText ? `${res.status} ${res.statusText}` : `HTTP ${res.status}`;
  try {
    const body = await res.json();
    if (typeof body.detail === "string") {
      detail = body.detail;
    } else if (Array.isArray(body.detail)) {
      // FastAPI/pydantic validation errors: [{loc, msg, ...}, ...] — surface
      // the actual reasons ("amount: Input should be greater than 0") instead
      // of a bare "422".
      const parts = (body.detail as Array<{ loc?: unknown[]; msg?: string }>).map((e) => {
        const seg =
          Array.isArray(e.loc) && e.loc.length ? String(e.loc[e.loc.length - 1]) : "";
        return e.msg ? (seg ? `${seg}: ${e.msg}` : e.msg) : "";
      });
      detail = parts.filter(Boolean).join("; ") || detail;
    } else if (body.detail != null) {
      detail = String(body.detail);
    }
  } catch {
    /* keep default detail */
  }
  return new ApiError(detail, res.status);
}

/** GET /api/backup/download — a fresh gzipped snapshot of the whole
 * database. Fetched (not a plain link) so the browser stamps it
 * `Sec-Fetch-Site: same-origin` everywhere, an installed phone app
 * included: the server refuses anything else, because the file holds the
 * stored key and webhook. The caller saves the blob. */
export async function downloadBackup(): Promise<{ blob: Blob; filename: string }> {
  const res = await fetch("/api/backup/download", { credentials: "same-origin" });
  if (!res.ok) throw await apiError(res);
  const disposition = res.headers.get("content-disposition") ?? "";
  const named = /filename="?([^";]+)"?/.exec(disposition);
  return { blob: await res.blob(), filename: named ? named[1] : "portfolio-backup.db.gz" };
}


/** One Calendar-tab event. kinds: earnings | dividend | macro | advisor. */
export interface CalendarEvent {
  date: string; // YYYY-MM-DD
  kind: "earnings" | "dividend" | "macro" | "advisor" | string;
  ticker: string | null;
  label: string;
  held: boolean;
  /** Best-effort source (Yahoo dividend fields) — show an est. tag. */
  est: boolean;
  // Advisor rows only — the registry fields behind the row: the call, its
  // action / size / anchor, the lifecycle state (open | order | missed |
  // followed | lapsed | superseded | reversed | expired) and the act-by day.
  call_id?: number;
  action?: string;
  size?: string;
  level?: number | null;
  status?: string;
  act_by?: string;
}

export interface CalendarFeed {
  window_days: number;
  /** How far back the feed reaches — history accumulates organically. */
  past_days: number;
  /** The SERVER's calendar day: the past/upcoming split point, so the page
   * never disagrees with the feed around midnight. */
  today: string;
  /** The first and last day the feed covers: whole months at both ends. */
  start: string;
  end: string;
  events: CalendarEvent[];
}

/** The tap-open card behind a past earnings event: the stored call
 * transcript's once-written LLM summary (or an honest has_transcript=false). */
export interface EarningsEventDetail {
  ticker: string;
  date: string;
  quarter: string | null;
  has_transcript: boolean;
  /** Null while the maintenance loop hasn't summarized the transcript yet. */
  summary: string | null;
  article_id: number | null;
  title: string | null;
}

// The page and every ticker list on it ask at once: one request, shared (review C9).
const knownTickersShared = shareFetch(() => request<KnownTickers>("/api/portfolio/tickers"));

export const api = {
  orders: () => request<OpenOrderRow[]>("/api/orders"),
  /** The free-trade counter; null until a budget is set in Settings. */
  tradeSlots: () => request<TradeSlots | null>("/api/orders/slots"),
  createOrder: (o: OpenOrderCreate) =>
    request<OpenOrder>("/api/orders", { method: "POST", body: JSON.stringify(o) }),
  updateOrder: (
    id: number,
    patch: { status?: string; quantity?: number; limit_price?: number; notes?: string }
  ) =>
    request<OpenOrder>(`/api/orders/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  deleteOrder: (id: number) => request<void>(`/api/orders/${id}`, { method: "DELETE" }),
  transactions: () => request<Transaction[]>("/api/portfolio/transactions"),
  createTransaction: (tx: TransactionCreate) =>
    request<Transaction>("/api/portfolio/transactions", {
      method: "POST",
      body: JSON.stringify(tx),
    }),
  updateTransaction: (id: number, tx: TransactionCreate) =>
    request<Transaction>(`/api/portfolio/transactions/${id}`, {
      method: "PUT",
      body: JSON.stringify(tx),
    }),
  deleteTransaction: (id: number) =>
    request<void>(`/api/portfolio/transactions/${id}`, { method: "DELETE" }),
  holdings: () => request<Holding[]>("/api/portfolio/holdings"),
  /** Record a stock split: rescales the ticker's transactions, orders,
   * alerts, watchlist targets and scorecard calls and resets its price
   * history. Not undoable — callers confirm first. 404 = no transactions
   * for the ticker, 422 = bad ratio (must be > 0 and ≠ 1). */
  applySplit: (ticker: string, ratio: number, effectiveDate: string) =>
    request<SplitResult>("/api/portfolio/splits", {
      method: "POST",
      body: JSON.stringify({ ticker, ratio, effective_date: effectiveDate }),
    }),
  /** Splits Yahoo lists that the book may not include yet (stored, offline). */
  splitOffers: () => request<SplitOffers>("/api/portfolio/splits/offers"),
  dismissSplitOffer: (o: { ticker: string; date: string; ratio: number }) =>
    request<{ changed: number }>("/api/portfolio/splits/offers/dismiss", {
      method: "POST",
      body: JSON.stringify({ ticker: o.ticker, date: o.date, ratio: o.ratio }),
    }),
  restoreSplitOffer: (o: { ticker: string; date: string; ratio: number }) =>
    request<{ changed: number }>("/api/portfolio/splits/offers/restore", {
      method: "POST",
      body: JSON.stringify({ ticker: o.ticker, date: o.date, ratio: o.ratio }),
    }),
  /** Dividends to confirm, worked out from Yahoo's stored history (offline). */
  dividendSuggestions: () => request<DividendSuggestions>("/api/portfolio/dividends/suggestions"),
  /** Record a suggestion as a DIVIDEND transaction. 201 = created, 200 = it
   * was confirmed already (the same transaction comes back). */
  confirmDividend: (c: DividendConfirm) =>
    request<Transaction>("/api/portfolio/dividends/confirm", {
      method: "POST",
      body: JSON.stringify(c),
    }),
  dismissDividends: (items: { ticker: string; ex_date: string }[]) =>
    request<{ changed: number }>("/api/portfolio/dividends/dismiss", {
      method: "POST",
      body: JSON.stringify({ items }),
    }),
  restoreDividends: (items: { ticker: string; ex_date: string }[]) =>
    request<{ changed: number }>("/api/portfolio/dividends/restore", {
      method: "POST",
      body: JSON.stringify({ items }),
    }),
  income: () => request<IncomeReport>("/api/portfolio/income"),
  /** The yearly tax summary; what is not picked follows the saved settings. */
  tax: (q: TaxQuery) => request<TaxReport>(`/api/portfolio/tax${taxQuery(q)}`),
  contribution: (period: string, since: string | null) =>
    request<ContributionReport>(
      `/api/portfolio/contribution?period=${period}${since ? `&since=${since}` : ""}`,
    ),
  depositSplit: (amount: number) =>
    request<DepositSplit>(`/api/portfolio/deposit-split?amount=${encodeURIComponent(amount)}`),
  calendar: () => request<CalendarFeed>("/api/calendar"),
  calendarEarningsDetail: (ticker: string, day: string) =>
    request<EarningsEventDetail>(
      `/api/calendar/earnings/${encodeURIComponent(ticker)}/${day}`
    ),
  summary: () => request<PortfolioSummary>("/api/portfolio/summary"),
  /** Force a LIVE quote pull server-side for everything tracked — the
   * dashboard ↻ button. Reads otherwise serve from the per-ticker cache,
   * kept warm by the 15-min background refresh. */
  refreshQuotes: () =>
    request<{ refreshed: number }>("/api/portfolio/refresh", { method: "POST" }),
  cash: () => request<CashReport>("/api/portfolio/cash"),
  history: () => request<HistoryPoint[]>("/api/portfolio/history"),
  performance: () => request<PerformancePoint[]>("/api/portfolio/performance"),
  knownTickers: knownTickersShared,
  /** Yahoo symbol search by company name or symbol (E10); [] when it is down. */
  search: (q: string) => request<SymbolMatch[]>(`/api/search?q=${encodeURIComponent(q)}`),
  /** Can the app price this symbol? Null when Yahoo cannot be asked. */
  checkTicker: (ticker: string) =>
    request<SymbolCheck>(`/api/search/check?ticker=${encodeURIComponent(ticker)}`),
  quote: (ticker: string) =>
    request<Quote>(`/api/portfolio/quote/${encodeURIComponent(ticker)}`),
  pastClose: (ticker: string, day: string) =>
    request<PastClose>(`/api/portfolio/close/${encodeURIComponent(ticker)}?day=${day}`),
  dataStatus: () => request<DataStatus>("/api/status"),
  shareCard: (period: SharePeriod) =>
    request<ShareCardData>(`/api/portfolio/share-card?period=${period}`),

  importPreview: (content: string) =>
    request<ImportPreview>("/api/portfolio/import/preview", {
      method: "POST",
      body: JSON.stringify({ content }),
    }),
  importCommit: (content: string, mapping: Record<string, string>) =>
    request<ImportResult>("/api/portfolio/import", {
      method: "POST",
      body: JSON.stringify({ content, mapping }),
    }),

  watchlist: () => request<WatchlistItem[]>("/api/watchlist"),
  watchlistQuotes: () => request<WatchlistRow[]>("/api/watchlist/quotes"),
  addWatchlist: (
    ticker: string,
    target_price: number | null,
    notes: string,
    zone: Partial<WatchlistZone> = {},
    theme_id: number | null = null
  ) =>
    request<WatchlistItem>("/api/watchlist", {
      method: "POST",
      body: JSON.stringify({ ticker, target_price, notes, ...zone, theme_id }),
    }),

  // The investor's themes (one per ticker; the theme belongs to the ticker).
  themes: () => request<Theme[]>("/api/themes"),
  createTheme: (theme: { name: string; cap_pct?: number | null; tickers?: string[] }) =>
    request<Theme>("/api/themes", { method: "POST", body: JSON.stringify(theme) }),
  // Partial; an explicit null cap_pct clears the cap.
  updateTheme: (id: number, patch: { name?: string; cap_pct?: number | null }) =>
    request<Theme>(`/api/themes/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteTheme: (id: number) => request<void>(`/api/themes/${id}`, { method: "DELETE" }),
  // Moves the ticker into the theme (out of any other); null = no theme.
  assignTheme: (ticker: string, theme_id: number | null) =>
    request<{ ticker: string; theme_id: number | null }>("/api/themes/assign", {
      method: "PUT",
      body: JSON.stringify({ ticker, theme_id }),
    }),
  removeWatchlist: (id: number) =>
    request<void>(`/api/watchlist/${id}`, { method: "DELETE" }),
  // Partial update; explicit null target_price clears the target.
  updateWatchlist: (id: number, patch: WatchlistPatch) =>
    request<WatchlistItem>(`/api/watchlist/${id}`, {
      method: "PATCH",
      body: JSON.stringify(patch),
    }),
  // The "notify at target" bell: arm/re-arm and disarm the linked alert.
  armTargetAlert: (itemId: number) =>
    request<Alert>(`/api/watchlist/${itemId}/alert`, { method: "POST" }),
  disarmTargetAlert: (itemId: number) =>
    request<void>(`/api/watchlist/${itemId}/alert`, { method: "DELETE" }),

  alerts: () => request<AlertRow[]>("/api/alerts"),
  alertsSummary: () => request<AlertSummary>("/api/alerts/summary"),
  createAlert: (alert: {
    ticker: string;
    rule: AlertRule;
    threshold: number;
    notes: string;
    repeat?: boolean;
    session_only?: boolean;
  }) => request<Alert>("/api/alerts", { method: "POST", body: JSON.stringify(alert) }),
  /** Change the two switches of a user-made alert. */
  updateAlert: (id: number, options: { repeat?: boolean; session_only?: boolean }) =>
    request<Alert>(`/api/alerts/${id}`, { method: "PATCH", body: JSON.stringify(options) }),
  deleteAlert: (id: number) => request<void>(`/api/alerts/${id}`, { method: "DELETE" }),
  rearmAlert: (id: number) => request<Alert>(`/api/alerts/${id}/rearm`, { method: "POST" }),
  markAlertsSeen: () => request<{ marked: number }>("/api/alerts/seen", { method: "POST" }),

  analysis: (ticker: string, period: string) =>
    request<Analysis>(`/api/analysis/${encodeURIComponent(ticker)}?period=${period}`),
  insights: (ticker: string) =>
    request<Insights>(`/api/insights/${encodeURIComponent(ticker)}`),

  settings: () => request<Settings>("/api/settings"),
  claudeStatus: (refresh = false) =>
    request<ClaudeStatus>(`/api/settings/claude-status${refresh ? "?refresh=true" : ""}`),
  updateSettings: (patch: SettingsUpdate) =>
    request<Settings>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(patch),
    }),
  testDiscord: () =>
    request<{ status: string }>("/api/settings/discord/test", { method: "POST" }),

  news: (ticker: string, limit?: number) =>
    request<NewsResponse>(
      `/api/news/${encodeURIComponent(ticker)}${limit ? `?limit=${limit}` : ""}`
    ),
  mood: () => request<MoodReport>("/api/news/mood"),
  tickerSentiment: (ticker: string) =>
    request<TickerSentimentDetail>(
      `/api/news/${encodeURIComponent(ticker)}/sentiment`
    ),
  latestBrief: (ticker: string) =>
    request<NewsBrief>(`/api/news/${encodeURIComponent(ticker)}/brief/latest`),
  refreshNews: (ticker: string) =>
    request<NewsRefreshResult>(`/api/news/${encodeURIComponent(ticker)}/refresh`, {
      method: "POST",
    }),
  analyzeNews: (ticker: string) =>
    request<NewsAnalyzeResult>(`/api/news/${encodeURIComponent(ticker)}/analyze`, {
      method: "POST",
    }),
  deepDiveNews: (ticker: string) =>
    request<NewsBrief>(`/api/news/${encodeURIComponent(ticker)}/deep-dive`, {
      method: "POST",
    }),
  newsSweepStatus: () => request<NewsSweepStatus>("/api/news/sweep"),
  // No body: the server runs at its full width (8 tickers in flight).
  startNewsSweep: () => request<NewsSweepStatus>("/api/news/sweep", { method: "POST" }),
  stopNewsSweep: () =>
    request<NewsSweepStatus>("/api/news/sweep/stop", { method: "POST" }),
  advisor: () => request<AdvisorResponse>("/api/advisor"),
  advisorReport: (id: number) => request<AdvisorReport>(`/api/advisor/${id}`),
  generateAdvisorReport: (kind: string) =>
    request<AdvisorReport>(`/api/advisor/${encodeURIComponent(kind)}`, {
      method: "POST",
    }),
  deleteAdvisorReport: (id: number) =>
    request<void>(`/api/advisor/${id}`, { method: "DELETE" }),
  scorecard: () => request<ScorecardResponse>("/api/advisor/scorecard"),
  advisorToday: () => request<TodayResponse>("/api/advisor/today"),
  /** Decline a call with a reason (WP5) — returns the row as the scorecard
   * now reads it; 409 when the call was already acted on. */
  declineCall: (id: number, reason: string) =>
    request<AdviceCall>(`/api/advisor/scorecard/calls/${id}/decline`, {
      method: "POST",
      body: JSON.stringify({ reason }),
    }),
  /** Undo a decline — the call stands again. */
  reconsiderCall: (id: number) =>
    request<AdviceCall>(`/api/advisor/scorecard/calls/${id}/decline`, { method: "DELETE" }),
  /** Dispute an open call (WP5b) — a flag, not a closure: the call stands
   * and the next Moves report must answer. 409 unless the call is open. */
  disputeCall: (id: number, text: string) =>
    request<AdviceCall>(`/api/advisor/scorecard/calls/${id}/dispute`, {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  /** Withdraw a dispute (a landed answer stays on the record). */
  withdrawDispute: (id: number) =>
    request<AdviceCall>(`/api/advisor/scorecard/calls/${id}/dispute`, { method: "DELETE" }),
  investorNotes: () => request<InvestorNotesResponse>("/api/advisor/notes"),
  advisorMaterial: () => request<MaterialResponse>("/api/advisor/material"),
  /** The shadow book — with advice vs without (WP6). */
  shadowBook: () => request<ShadowBookResponse>("/api/advisor/shadow"),
  /** The per-holding playbook (WP6). */
  playbook: () => request<PlaybookResponse>("/api/advisor/playbook"),
  /** The live conduct checks over the last 90 days of the trade log (WP6). */
  conduct: () => request<ConductReport>("/api/portfolio/conduct"),
  createInvestorNote: (n: { ticker?: string | null; theme_id?: number | null; text: string; standing?: boolean }) =>
    request<InvestorNote>("/api/advisor/notes", { method: "POST", body: JSON.stringify(n) }),
  updateInvestorNote: (id: number, patch: { text?: string; standing?: boolean; archived?: boolean }) =>
    request<InvestorNote>(`/api/advisor/notes/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  deleteInvestorNote: (id: number) =>
    request<void>(`/api/advisor/notes/${id}`, { method: "DELETE" }),
  /** The weekly recap; `week` = any day of the wanted week (default: the
   * most recent week whose Sunday has arrived). */
  advisorRecap: (week?: string) =>
    request<RecapResponse>(
      `/api/advisor/recap${week ? `?week=${encodeURIComponent(week)}` : ""}`
    ),
  extractCalls: (limit?: number) =>
    request<ExtractStatus>("/api/advisor/scorecard/extract", {
      method: "POST",
      body: JSON.stringify(limit ? { limit } : {}),
    }),
  extractStatus: () =>
    request<ExtractStatus>("/api/advisor/scorecard/extract"),
  stopExtract: () =>
    request<ExtractStatus>("/api/advisor/scorecard/extract/stop", {
      method: "POST",
    }),
  discovery: () => request<DiscoveryResponse>("/api/discovery"),
  /** One candidate in full, its research write-up included. */
  discoveryCandidate: (id: number) => request<Candidate>(`/api/discovery/${id}`),
  discoveryQuotes: () =>
    request<{ quotes: CandidateQuote[] }>("/api/discovery/quotes"),
  runDiscovery: () =>
    request<DiscoveryRunResult>("/api/discovery/run", { method: "POST" }),
  promoteCandidate: (id: number) =>
    request<Candidate>(`/api/discovery/${id}/promote`, { method: "POST" }),
  dismissCandidate: (id: number, reason?: DismissReason) =>
    request<Candidate>(`/api/discovery/${id}/dismiss`, {
      method: "POST",
      ...(reason ? { body: JSON.stringify({ reason }) } : {}),
    }),
  dailyBrief: (date?: string) =>
    request<DailyBriefResponse>(
      date ? `/api/daily-brief?date=${encodeURIComponent(date)}` : "/api/daily-brief"
    ),
  generateDailyBrief: () =>
    request<DailyBrief>("/api/daily-brief", { method: "POST" }),
  orchestratorStatus: () => request<OrchestratorStatus>("/api/orchestrator"),
  // No body: the server runs at its full width (8 in flight).
  runOrchestrator: () => request<OrchestratorStatus>("/api/orchestrator/run", { method: "POST" }),
  stopOrchestrator: () =>
    request<OrchestratorStatus>("/api/orchestrator/stop", { method: "POST" }),
  deleteNewsArticle: (ticker: string, id: number) =>
    request<void>(`/api/news/${encodeURIComponent(ticker)}/${id}`, {
      method: "DELETE",
    }),

  risk: () => request<RiskReport>("/api/portfolio/risk"),
  goal: () => request<GoalReport>("/api/goal"),
  goalTrack: () => request<GoalTrackResponse>("/api/goal/track"),
  updateGoal: (config: {
    // null explicitly clears a field (present-with-null); omit to leave it.
    target_amount?: number | null;
    target_date?: string | null;
    // The contribution schedule (2026-09-15): steps of (from, monthly) in
    // any order, the earliest on or before today; [] or null clears it.
    schedule?: { from: string; monthly: number }[] | null;
    expected_return_pct?: number | null;
    // Yearly inflation in percent; null turns it off, 0 is a rate (E5).
    inflation_pct?: number | null;
  }) => request<GoalReport>("/api/goal", { method: "PUT", body: JSON.stringify(config) }),
  otherAssets: () => request<OtherAssetsList>("/api/goal/assets"),
  addOtherAsset: (a: { name: string; kind: OtherAssetKind; currency: string; value: number; date?: string }) =>
    request<OtherAssetsList>("/api/goal/assets", { method: "POST", body: JSON.stringify(a) }),
  editOtherAsset: (id: number, a: { name?: string; kind?: OtherAssetKind; currency?: string }) =>
    request<OtherAssetsList>(`/api/goal/assets/${id}`, { method: "PUT", body: JSON.stringify(a) }),
  addOtherAssetValue: (id: number, v: { value: number; date?: string }) =>
    request<OtherAssetsList>(`/api/goal/assets/${id}/values`, { method: "POST", body: JSON.stringify(v) }),
  cashflows: () => request<CashFlow[]>("/api/cashflows"),
  addCashFlow: (flow: { date: string; amount: number; currency: string; notes: string; kind?: string }) =>
    request<CashFlow>("/api/cashflows", { method: "POST", body: JSON.stringify(flow) }),
  updateCashFlow: (id: number, flow: CashFlowEdit) =>
    request<CashFlow>(`/api/cashflows/${id}`, { method: "PUT", body: JSON.stringify(flow) }),
  addExchange: (ex: {
    date: string;
    from_currency: string;
    from_amount: number;
    to_currency: string;
    to_amount: number;
    notes: string;
  }) => request<CashFlow[]>("/api/cashflows/exchange", { method: "POST", body: JSON.stringify(ex) }),
  pairCandidates: () => request<PairCandidate[]>("/api/cashflows/pair-candidates"),
  pairCashFlows: (first_id: number, second_id: number) =>
    request<CashFlow[]>("/api/cashflows/pair", {
      method: "POST",
      body: JSON.stringify({ first_id, second_id }),
    }),
  /** Never offer this withdrawal and deposit as one exchange again. */
  dismissPairCandidate: (withdrawal_id: number, deposit_id: number) =>
    request<void>("/api/cashflows/pair-candidates/dismiss", {
      method: "POST",
      body: JSON.stringify({ withdrawal_id, deposit_id }),
    }),
  baseCurrencyImpact: () => request<BaseCurrencyImpact>("/api/settings/base-currency-impact"),
  deleteCashFlow: (id: number) =>
    request<void>(`/api/cashflows/${id}`, { method: "DELETE" }),
};
