from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import DAY_RULES, AlertRule, TxType


# ---------- Transactions ----------

class TransactionBase(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)  # 1e999 once nulled the totals
    ticker: str = Field(min_length=1, max_length=20)
    type: TxType
    date: date
    quantity: float = 0.0
    price: float = 0.0
    fees: float = 0.0
    notes: str = ""

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, v: str) -> str:
        v = v.strip().upper()
        if not v:  # min_length counted the spaces
            raise ValueError("ticker is required")
        return v

    @field_validator("quantity", "price", "fees")
    @classmethod
    def non_negative(cls, v: float) -> float:
        if v < 0:
            raise ValueError("must be non-negative")
        return v


class TransactionCreate(TransactionBase):
    # The resting order this transaction executes (the ✓ flow hands it over)
    # so the link never has to be guessed from ticker+side — with two open
    # same-side orders the guess once linked the still-resting sibling.
    order_id: int | None = None
    # The advisor call this trade answers (the Filled button, 2026-09-10):
    # must name a call on the same ticker and side; the scorecard then reads
    # the fill as acting on that call whatever its date.
    advice_call_id: int | None = None
    # Record a SELL larger than the position held on its date anyway (the
    # log starts mid-history). Never stored: excluded when building the row.
    allow_oversell: bool = False


class TransactionOut(BaseModel):
    """Serialization view of a stored transaction. Deliberately NOT a subclass
    of TransactionBase, for CashFlowOut's reason: the input checks would run
    again on stored rows, and one odd row (a negative fee from a CSV) then
    answered 500 for the whole list, the row to correct included."""
    model_config = ConfigDict(from_attributes=True)
    ticker: str
    type: TxType
    date: date
    quantity: float = 0.0
    price: float = 0.0
    fees: float = 0.0
    notes: str = ""
    id: int
    created_at: datetime
    advice_call_id: int | None = None
    # Display currency (stored or suffix-derived, offline) and per-row P&L, computed
    # on LIST reads by replaying the log (single-row create/update responses
    # leave them null — the table reloads after every mutation anyway).
    # SELL: realized against the average cost sold. BUY: price-only % from
    # the purchase price to the last STORED close (a stat, not accounting).
    # DIVIDEND: nothing — the amount already is the income.
    currency: str = "USD"
    realized_pnl: float | None = None
    realized_pnl_pct: float | None = None
    since_pct: float | None = None
    # SELL rows only: how far the sale exceeds the position held at that
    # point of the replay (earlier buys missing from the log); else null.
    oversold_by: float | None = None


# ---------- Corporate actions ----------

class SplitRequest(BaseModel):
    """A stock split to apply to the stored book: ratio 2 = 2-for-1, 0.5 =
    a 1-for-2 reverse split; rows dated before effective_date move."""
    model_config = ConfigDict(allow_inf_nan=False)
    ticker: str = Field(min_length=1, max_length=20)
    ratio: float = Field(gt=0)
    effective_date: date

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, v: str) -> str:
        return v.strip().upper()

    @field_validator("ratio")
    @classmethod
    def not_one(cls, v: float) -> float:
        if v == 1:
            raise ValueError("a 1-for-1 split changes nothing")
        return v


class SplitResult(BaseModel):
    ticker: str
    ratio: float
    effective_date: date
    transactions_adjusted: int
    orders_adjusted: int
    alerts_adjusted: int
    watchlist_adjusted: int
    calls_adjusted: int
    price_bars_purged: int


class SplitOfferOut(BaseModel):
    """A split Yahoo lists that the book may not include yet (stage 9, E9).
    ratio = shares after / shares before. state: "offer" (the trades before
    it are on the old basis), "check" (the prices cannot tell; reason says
    why: no_prices, no_priced_trades, small_ratio, unclear) or "mixed" (some
    trades look adjusted and some do not). trades = how many trades Apply
    would rescale; held = the ticker is an open position."""
    ticker: str
    date: date
    ratio: float
    label: str  # "2-for-1"
    state: str
    reason: str = ""
    trades: int
    held: bool


class SplitDismissedOut(BaseModel):
    ticker: str
    date: date
    ratio: float
    label: str


class SplitOffers(BaseModel):
    offers: list[SplitOfferOut]
    dismissed: list[SplitDismissedOut]


class SplitOfferKey(BaseModel):
    """Names one listed split: the ticker, Yahoo's day and ratio."""
    model_config = ConfigDict(allow_inf_nan=False)
    ticker: str = Field(min_length=1, max_length=20)
    date: date
    ratio: float = Field(gt=0)

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, v: str) -> str:
        return v.strip().upper()


# ---------- Dividends: suggestions and income (stage 9, E1) ----------

class DividendSuggestionOut(BaseModel):
    """A dividend the book looks owed and has no record of: shares held
    before the ex-date x Yahoo's amount per share, gross (before tax), in
    the ticker's currency. Not a transaction until it is confirmed."""
    model_config = ConfigDict(from_attributes=True)
    ticker: str
    ex_date: date
    shares: float
    per_share: float
    amount: float
    currency: str


class DividendWaiting(BaseModel):
    """A ticker whose suggestions are not shown: reason "split" (a split to
    apply or dismiss first; detail names it), "unit" (pence or pounds not
    known yet) or "currency" (Yahoo lists the dividend in another currency)."""
    model_config = ConfigDict(from_attributes=True)
    ticker: str
    reason: str
    detail: str = ""


class DividendSuggestions(BaseModel):
    suggestions: list[DividendSuggestionOut]
    dismissed: list[DividendSuggestionOut]
    waiting: list[DividendWaiting]
    # When a dividend history was last read from Yahoo (ISO, UTC); null = never.
    checked_at: str | None = None


class DividendKey(BaseModel):
    ticker: str = Field(min_length=1, max_length=20)
    ex_date: date

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, v: str) -> str:
        return v.strip().upper()


class DividendKeys(BaseModel):
    items: list[DividendKey] = Field(min_length=1, max_length=1000)


class DividendConfirm(DividendKey):
    """Confirm a suggestion: creates the DIVIDEND transaction. amount
    defaults to the suggested gross amount (type the net amount when tax was
    withheld); paid_on is the transaction's date and defaults to the ex-date
    (type the payment day)."""
    model_config = ConfigDict(allow_inf_nan=False)
    paid_on: date | None = None
    amount: float | None = Field(default=None, gt=0)
    notes: str | None = None


class DividendDecisionResult(BaseModel):
    changed: int


class IncomePeriod(BaseModel):
    key: str  # "2026-11" or "2026"
    total: float
    by_ticker: dict[str, float]


class IncomeHolding(BaseModel):
    ticker: str
    currency: str
    shares: float
    # Dividends per share over the last 12 months (ticker's currency).
    dps_12m: float | None = None
    # The next 12 months, estimated: shares x dps_12m, native and base.
    forward: float | None = None
    forward_base: float | None = None
    yield_on_cost_pct: float | None = None
    received_12m: float = 0.0  # recorded, base currency
    # Why there is no estimate: "split", "unit", "currency", "no_history"; "" = fine.
    note: str = ""


class IncomeReport(BaseModel):
    """Recorded dividends in the base currency, each converted at the stored
    rate of its own date: the last 24 months and every year, by ticker; the
    last 12 months against the 12 before; an estimate for the next 12."""
    base_currency: str
    months: list[IncomePeriod]
    years: list[IncomePeriod]
    tickers: list[str]
    recorded_count: int
    last_12m: float
    prior_12m: float
    forward_12m: float | None = None
    forward_incomplete: bool = False
    holdings: list[IncomeHolding]
    unconverted: list[str] = []


# ---------- Tax summary (stage 12, E2) ----------
#
# Native amounts are in the ticker's (or the cash row's) own currency; the
# *_tax ones in the report's tax currency, at the rate of each row's own
# date. None = not known (no stored rate, or no cost for shares the book did
# not hold). Flags: "no_rate" (no rate for the row's date), "no_buy_rate" (a
# purchase in the cost has none), "currency_unknown" (a London ticker whose
# pounds-or-dollars unit is not known), "oversold" (sold more than the book
# held: the rest has an unknown cost), "split" (a split typed as extra shares
# was read on these shares).

class TaxSalePart(BaseModel):
    # "lot" (first in, first out), "pool" (average cost) or "unmatched".
    kind: str
    quantity: float
    acquired: date | None = None
    held_since: date | None = None
    days_held: int | None = None
    source: str = ""
    lot_id: int | None = None
    rate_buy: float | None = None
    proceeds: float
    cost: float | None = None
    gain: float | None = None
    proceeds_tax: float | None = None
    cost_tax: float | None = None
    gain_tax: float | None = None


class TaxSale(BaseModel):
    transaction_id: int | None = None
    date: date
    ticker: str
    currency: str
    quantity: float            # as recorded
    quantity_matched: float    # the shares the book held for it
    fees: float
    price: float
    rate: float | None = None  # the sale date's rate
    proceeds: float | None = None
    cost: float | None = None
    gain: float | None = None
    proceeds_tax: float | None = None
    cost_tax: float | None = None
    gain_tax: float | None = None
    counted: bool              # in the converted totals
    acquired: date | None = None
    held_since: date | None = None
    days_held: int | None = None
    lots: int
    unmatched_quantity: float = 0.0
    unmatched_proceeds: float | None = None
    unmatched_proceeds_tax: float | None = None
    parts: list[TaxSalePart]
    flags: list[str] = []


class TaxDividendPayment(BaseModel):
    transaction_id: int | None = None
    date: date
    ticker: str
    currency: str
    amount: float
    rate: float | None = None
    amount_tax: float | None = None
    flags: list[str] = []


class TaxDividendTicker(BaseModel):
    ticker: str
    currency: str
    count: int
    amount: float
    amount_tax: float          # the payments with a rate
    left_out: int              # payments with no rate
    payments: list[TaxDividendPayment]


class TaxCashIncome(BaseModel):
    id: int | None = None
    date: date
    kind: str                  # interest | reward
    currency: str
    amount: float
    rate: float | None = None
    amount_tax: float | None = None
    notes: str = ""
    flags: list[str] = []


class TaxFee(BaseModel):
    transaction_id: int | None = None
    date: date
    ticker: str
    type: str
    currency: str
    fees: float
    rate: float | None = None
    fees_tax: float | None = None
    flags: list[str] = []


class TaxSplitRead(BaseModel):
    """A split typed by hand as extra shares at a token price, read as the
    split it is: not a purchase, not a sale."""
    ticker: str
    date: date
    ratio: float
    label: str
    factor: float | None = None
    transaction_id: int | None = None
    trade_type: str
    trade_date: date
    trade_quantity: float
    trade_price: float


class TaxSalesTotals(BaseModel):
    count: int
    counted: int
    left_out: int
    proceeds: float
    cost: float
    gain: float
    gains: float
    losses: float
    unmatched_count: int
    unmatched_proceeds: float
    unmatched_left_out: int


class TaxAmountTotal(BaseModel):
    count: int
    amount: float
    left_out: int


class TaxTotals(BaseModel):
    sales: TaxSalesTotals
    dividends: TaxAmountTotal
    interest: TaxAmountTotal
    rewards: TaxAmountTotal
    fees: TaxAmountTotal


class TaxNativeTotal(BaseModel):
    currency: str
    sales: int
    proceeds: float
    cost: float
    gain: float
    dividends: float
    interest: float
    rewards: float
    fees: float


class TaxDefaults(BaseModel):
    method: str
    currency: str


class TaxReport(BaseModel):
    year: int
    method: str                # average | fifo
    currency: str              # the tax currency
    base_currency: str
    defaults: TaxDefaults      # the saved settings
    years: list[int]           # with a sale, a dividend, interest or a reward
    methods: list[str]
    currencies: list[str]
    sales: list[TaxSale]
    dividends: list[TaxDividendTicker]
    interest: list[TaxCashIncome]
    fees: list[TaxFee]
    splits: list[TaxSplitRead]
    totals: TaxTotals
    native_totals: list[TaxNativeTotal]


# ---------- Open orders ----------

class OpenOrderCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)  # 1e999 once nulled the totals
    ticker: str = Field(min_length=1, max_length=20)
    side: Literal["BUY", "SELL"]
    order_type: Literal["limit", "stop", "market"] = "limit"
    quantity: float = Field(gt=0)
    # Limit price, or the trigger price for stops, in the quote currency
    # (GBP for London listings, not pence). A market order has none — it
    # executes at whatever the (next) open trades at.
    limit_price: float | None = Field(default=None, gt=0)
    placed_at: date | None = None  # defaults to today
    notes: str = ""
    # The advisor call this order answers (the Placed button on a call row):
    # stored on the order as provenance. The scorecard keeps matching orders
    # to calls by ticker + side + follow window, so a hand-recorded order
    # without it counts exactly as before.
    advice_call_id: int | None = None

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, v: str) -> str:
        return v.strip().upper()

    @model_validator(mode="after")
    def price_matches_type(self):
        if self.order_type == "market":
            self.limit_price = None
        elif self.limit_price is None:
            raise ValueError(f"A {self.order_type} order needs a price")
        return self


class OpenOrderUpdate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)  # 1e999 once nulled the totals
    """Partial update: omitted fields stay unchanged. Setting status to
    filled/cancelled stamps resolved_at; back to open clears it."""
    status: Literal["open", "filled", "cancelled"] | None = None
    quantity: float | None = Field(default=None, gt=0)
    limit_price: float | None = Field(default=None, gt=0)
    notes: str | None = None


class OpenOrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    ticker: str
    side: str
    order_type: str
    quantity: float
    limit_price: float | None
    currency: str
    placed_at: date
    notes: str
    status: str
    created_at: datetime
    resolved_at: datetime | None
    filled_transaction_id: int | None
    advice_call_id: int | None = None


class OpenOrderRow(OpenOrderOut):
    """List row with the live read: last price, how far the trigger sits,
    and whether the market has traded through it (reconcile with the
    broker). Resolved rows skip the live fields."""
    last_price: float | None = None
    distance_pct: float | None = None  # trigger vs last; sign = trigger above/below
    crossed: bool = False
    est_value: float | None = None  # quantity × trigger, in the order currency


# ---------- Watchlist ----------

class _ZoneFields(BaseModel):
    """The entry discipline as numbers (2026-09-06 review, U12): the buy
    zone [low, high], the invalidation level below which the thesis is
    void, and the next dated catalyst (a short label, an optional date).
    All optional; a zone needs both ends, low <= high."""
    zone_low: float | None = Field(default=None, gt=0)
    zone_high: float | None = Field(default=None, gt=0)
    invalidation: float | None = Field(default=None, gt=0)
    next_event: str | None = Field(default=None, max_length=200)
    next_event_date: date | None = None

    @model_validator(mode="after")
    def zone_is_ordered(self):
        if (self.zone_low is None) != (self.zone_high is None):
            raise ValueError("A zone needs both its low and its high")
        if self.zone_low is not None and self.zone_low > self.zone_high:
            raise ValueError("zone_low must not exceed zone_high")
        return self


class WatchlistCreate(_ZoneFields):
    model_config = ConfigDict(allow_inf_nan=False)  # 1e999 once nulled the totals
    ticker: str = Field(min_length=1, max_length=20)
    target_price: float | None = None
    notes: str = ""
    # Optional: put the new name in one of the investor's themes (0033) on
    # the way in. The theme belongs to the ticker, not to this row.
    theme_id: int | None = None

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, v: str) -> str:
        return v.strip().upper()


class WatchlistUpdate(_ZoneFields):
    """Partial update: omitted fields stay unchanged; an explicit null
    clears the target, the zone (both ends), the invalidation or the event
    date (the router reads model_fields_set, not is-None)."""
    model_config = ConfigDict(allow_inf_nan=False)  # 1e999 once nulled the totals
    target_price: float | None = None
    notes: str | None = None


class WatchlistOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    ticker: str
    target_price: float | None
    notes: str
    added_at: datetime
    zone_low: float | None = None
    zone_high: float | None = None
    invalidation: float | None = None
    next_event: str = ""
    next_event_date: date | None = None


# ---------- Themes ----------

class ThemeOut(BaseModel):
    id: int
    name: str
    cap_pct: float | None = None
    color: int = 0
    tickers: list[str] = []


class ThemeCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=60)
    cap_pct: float | None = Field(default=None, gt=0, le=100)
    # Members to start with (each moves here from any theme it was in).
    tickers: list[str] = []


class ThemeUpdate(BaseModel):
    """Partial update: omitted fields stay; an explicit null cap clears it
    (the router reads model_fields_set)."""
    model_config = ConfigDict(allow_inf_nan=False)
    name: str | None = Field(default=None, min_length=1, max_length=60)
    cap_pct: float | None = Field(default=None, gt=0, le=100)


class ThemeAssign(BaseModel):
    """Put a ticker in a theme (it leaves any other), or theme_id null to
    take it out of every theme."""
    ticker: str = Field(min_length=1, max_length=20)
    theme_id: int | None = None


# ---------- Alerts ----------

class AlertCreate(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)  # 1e999 once nulled the totals
    ticker: str = Field(min_length=1, max_length=20)
    rule: AlertRule
    # Price level for PRICE_* rules, in the ticker's quote currency (GBP for
    # London, not pence); positive percent magnitude for DAY_* rules.
    # COST_* rules: positive percent away from the average cost (under 100
    # for COST_BELOW).
    threshold: float = Field(gt=0)
    notes: str = ""
    # Day-move rules only: fire again at the next session after firing.
    repeat: bool = False
    # Judge on regular-session data only (no pre-market / after-hours prints).
    session_only: bool = False

    @field_validator("ticker")
    @classmethod
    def normalize_ticker(cls, v: str) -> str:
        return v.strip().upper()

    @model_validator(mode="after")
    def check_rule_options(self) -> "AlertCreate":
        if self.repeat and self.rule not in DAY_RULES:
            raise ValueError("Repeat is only for the day-move rules")
        if self.rule == AlertRule.COST_BELOW and self.threshold >= 100:
            raise ValueError("A fall from your cost must be under 100%")
        return self


class AlertPatch(BaseModel):
    """The two switches of an existing, user-made alert."""
    repeat: bool | None = None
    session_only: bool | None = None


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    ticker: str
    rule: AlertRule
    threshold: float
    notes: str
    created_at: datetime
    triggered_at: datetime | None
    triggered_price: float | None
    seen_at: datetime | None
    repeat: bool = False
    session_only: bool = False
    # Set when this alert is the armed bell for a watchlist target.
    watchlist_item_id: int | None = None
    # Set when this alert watches an advisor call's anchor level — created
    # and retired by the scorecard's alert sync, not by hand.
    advice_call_id: int | None = None


class AlertRow(AlertOut):
    """Alert enriched with live market state for the Alerts page."""
    name: str = ""
    currency: str = "USD"
    price: float | None = None
    day_change_pct: float | None = None
    # % move from the current price to the threshold (armed price rules only).
    to_trigger_pct: float | None = None
    # COST_* rules only (None on the others): whether the ticker is held now,
    # its average cost and the price the rule triggers at, in `currency`.
    held: bool | None = None
    avg_cost: float | None = None
    trigger_price: float | None = None


class TriggeredAlert(BaseModel):
    id: int
    ticker: str
    rule: AlertRule
    threshold: float
    triggered_price: float | None
    currency: str
    triggered_at: datetime


class AlertSummary(BaseModel):
    armed: int
    triggered: int
    unseen: int
    # Most recent unseen triggers, newest first — feeds browser notifications.
    latest: list[TriggeredAlert]


# ---------- News ----------

class NewsArticleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    ticker: str
    url: str
    title: str
    source: str
    published_at: datetime | None
    fetched_at: datetime
    # The opening of the scraped page text (NewsArticle.excerpt); the full
    # text stays in the store for the lenses.
    excerpt: str
    # LLM sentiment — NULL until the article has been analyzed.
    sentiment: str | None
    sentiment_score: float | None
    sentiment_rationale: str | None
    sentiment_model: str | None
    analyzed_at: datetime | None


class TickerSentiment(BaseModel):
    """Aggregate over a ticker's analyzed articles."""
    analyzed: int
    bullish: int
    bearish: int
    neutral: int
    avg_score: float
    label: str  # bullish / bearish / neutral


class SentimentTrailPoint(BaseModel):
    date: date
    label: str
    avg_score: float


class TickerSentimentDetail(BaseModel):
    """Rollup + flip + freshness + snapshot trail for one ticker — the
    Research page's sentiment block."""
    rollup: TickerSentiment | None = None
    flipped: bool = False
    prev_label: str | None = None
    latest_news_at: datetime | None = None
    articles_7d: int = 0
    trail: list[SentimentTrailPoint] = []


class MoodFlip(BaseModel):
    ticker: str
    date: date
    from_label: str
    to_label: str


class MoodHistoryPoint(BaseModel):
    """One day's breadth across the swept universe (MARKET kept separate)."""
    date: date
    bullish: int
    neutral: int
    bearish: int
    avg_score: float | None = None
    market_score: float | None = None


class MarketMood(BaseModel):
    """The MARKET pseudo-ticker's current rollup state."""
    label: str | None = None
    avg_score: float | None = None
    analyzed: int = 0
    flipped: bool = False
    prev_label: str | None = None
    latest_news_at: datetime | None = None


class MoodName(BaseModel):
    """One tracked ticker on the News page's picker: its current rating."""
    ticker: str
    held: bool
    label: str | None = None
    avg_score: float | None = None
    flipped: bool = False
    articles_7d: int = 0
    latest_news_at: datetime | None = None


class MoodTally(BaseModel):
    """The rated articles of the last seven days, counted."""
    articles: int
    good: int
    neutral: int
    bad: int
    net: int   # the share of good articles minus the share of bad ones, -100..100
    tone: str  # good / fairly good / mixed / fairly bad / bad


class MoodTrendPoint(BaseModel):
    """`net` of the seven days up to this one."""
    date: date
    yours: int | None = None
    market: int | None = None


class MoodReport(BaseModel):
    """Cross-universe sentiment gauge: the week's mood, breadth over holdings +
    watchlist, position-weighted score, recent flips, market state, history."""
    as_of: date
    yours_week: MoodTally | None = None   # holdings + watchlist; None: too few articles
    market_week: MoodTally | None = None  # the market's own feed
    trend: list[MoodTrendPoint] = []
    tickers: int
    bullish: int
    neutral: int
    bearish: int
    unrated: int
    avg_score: float | None = None       # unweighted mean over rated tickers
    weighted_score: float | None = None  # holdings, weighted by market value
    label: str | None = None
    flips: list[MoodFlip] = []
    market: MarketMood | None = None
    history: list[MoodHistoryPoint] = []
    names: list[MoodName] = []           # holdings first, then the watchlist


class NewsBriefOut(BaseModel):
    """A stored deep-dive narrative ("advisor brief") for a ticker."""
    model_config = ConfigDict(from_attributes=True, protected_namespaces=())
    id: int
    ticker: str
    created_at: datetime
    model: str
    article_count: int
    content: str


class NewsResponse(BaseModel):
    """Stored articles plus integration state, so the UI can explain setup."""
    # The newest `limit` articles; `total` / `unanalyzed` count every stored
    # one, and `sentiment` rolls all of them up.
    articles: list[NewsArticleOut]
    total: int = 0
    unanalyzed: int = 0
    sentiment: TickerSentiment | None = None
    # Deep-dive briefs, newest first (bounded history).
    briefs: list[NewsBriefOut] = []
    # Integration state: the web-search and AI switches, and whether Claude
    # Code is installed (llm_ready).
    web_enabled: bool
    llm_enabled: bool
    llm_ready: bool


class NewsRefreshResult(BaseModel):
    found: int
    added: int
    failed: int


class NewsAnalyzeResult(BaseModel):
    analyzed: int
    failed: int
    remaining: int


class SweepTicker(BaseModel):
    """Per-ticker progress inside a news sweep."""
    ticker: str
    stage: str  # pending | fetch | analyze | deep_dive | done | error
    found: int
    added: int
    analyzed: int
    brief_written: bool
    deep_dive_skipped: bool
    error: str | None


class NewsSweepStatus(BaseModel):
    """Progress of the cross-ticker news sweep (one long background job)."""
    running: bool
    state: str  # idle | running | done | stopped | paused_rate_limited | error
    started_at: str | None
    finished_at: str | None
    model: str
    think: str
    total: int
    completed: int
    workers: int = 1  # internal width (1 = strict single-call)
    current_ticker: str | None
    current_stage: str | None
    throttled_until: str | None
    message: str | None
    tickers: list[SweepTicker]
    # When articles were last fetched, from the DB (max fetched_at) — covers
    # sweeps, One Button runs AND per-ticker refreshes, and survives backend
    # restarts (unlike the in-memory started_at/finished_at above). None
    # until the first article is ever stored.
    articles_fresh_at: datetime | None = None


# ---------- Advisor (portfolio-level LLM analysis) ----------

class AdvisorReportOut(BaseModel):
    """A stored portfolio analysis, with the digest the model saw — the
    detail shape (GET /api/advisor/{id}) and the generate response."""
    model_config = ConfigDict(from_attributes=True, protected_namespaces=())
    id: int
    kind: str  # "review" | "moves" | "journal" (pre-0014 kinds relabeled)
    created_at: datetime
    model: str
    digest: str
    content: str


class CallDiffItem(BaseModel):
    """One ticker whose bottom-line call differs from the previous same-kind
    report's: added (new, or a hold/watch turned into a commitment),
    changed (action escalated, size, anchor level or window moved),
    stood_down (a commitment turned into a hold/watch), dropped (a
    commitment left out — withdrawn under the contract) or reversed (the
    other side). `action` is the newer line's for added/changed/reversed
    and the withdrawn one's for stood_down/dropped."""
    ticker: str
    action: str
    change: str  # added | changed | stood_down | dropped | reversed
    note: str


class CallDiff(BaseModel):
    """The machine-made changelog between a report's bottom line and the
    previous same-kind report's (2026-09-06 review, U3/M2): compared by
    ticker from the deterministic parser, never by the model. `summary` is
    the one-liner for the history picker; `unchanged` counts commitments
    restated as they were."""
    prev_report_id: int
    prev_created_at: datetime
    items: list[CallDiffItem]
    unchanged: int
    summary: str


class AdvisorReportRow(BaseModel):
    """A stored report in the list view. The digest (100k+ chars per report)
    stays behind GET /api/advisor/{id}; these digest_* fields carry the small
    snapshot summary the UI shows per row."""
    model_config = ConfigDict(protected_namespaces=())
    id: int
    kind: str  # "review" | "moves" | "journal" (pre-0014 kinds relabeled)
    created_at: datetime
    model: str
    # Full markdown for the newest report of each lens only; older rows
    # carry None and load on demand via GET /api/advisor/{id} — the list
    # otherwise shipped every report ever written (0.5 MB and growing).
    content: str | None
    digest_as_of: str | None = None
    digest_snapshot: str | None = None
    digest_unpriced: str | None = None
    # What this report's bottom line changed against the previous report of
    # the same lens — moves reports only (the sizing lens with a
    # machine-shaped bottom line); None for other kinds, the first report
    # of the lens, or a prose bottom line on either side.
    diff: CallDiff | None = None


class AdvisorResponse(BaseModel):
    """Stored reports plus integration state, so the UI can explain setup."""
    reports: list[AdvisorReportRow]
    llm_enabled: bool
    llm_ready: bool


class AskRequest(BaseModel):
    """One free-form question for the conversational advisor."""
    question: str
    # The stored exchange the question follows up on (the UI's ↩ button):
    # embedded in full in the context, even when it has scrolled out of
    # the recent-trail window.
    follow_up_id: int | None = None


class AdvisorQuestionOut(BaseModel):
    """A stored exchange with the conversational advisor (question + answer;
    unlike reports, no context digest is kept)."""
    model_config = ConfigDict(from_attributes=True, protected_namespaces=())
    id: int
    created_at: datetime
    model: str
    question: str
    answer: str  # markdown prose


class AskHistoryResponse(BaseModel):
    """Stored conversational exchanges, newest first."""
    questions: list[AdvisorQuestionOut]


class AdviceCallOut(BaseModel):
    """One standing call, scored on read: was it followed (trade log), and
    what did the price do while it stood (price store). Nulls mean "not
    knowable" — no close resolved, or the window hasn't elapsed."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    report_id: int
    kind: str
    created_at: datetime  # first made
    ticker: str
    # Company name (the look-alike ticker guard) — null on pre-0019 rows
    # until a fold fills it; reads may borrow the discovery pool's name for
    # display without storing it.
    name: str | None = None
    action: str  # buy | trim | exit (latest wording)
    size_hint: str
    rationale: str
    price_at_call: float | None
    currency: str
    last_affirmed_at: datetime | None = None
    times_affirmed: int = 1
    reversed_at: datetime | None = None
    # The adviser stood the call down with an explicit bottom-line hold —
    # judged only while it stood, counted apart from ignored (like lapsed).
    superseded_at: datetime | None = None
    horizon_date: date | None = None  # stated event date, shortens the window
    followed: str = "no"  # yes | partial | no | order
    # open | followed | reversed | expired | lapsed | superseded | declined
    status: str = "open"
    # The day an un-entered buy proposal lapsed — its own lens went
    # LAPSE_SILENT_TRADING_DAYS trading days without re-pitching it
    # (audit #3). Null for live, followed, reversed and sell-side calls.
    lapsed_on: date | None = None
    # The close the return is measured from (the last stored close before
    # the call's day — the same one price_at_call shows) and the latest
    # close it runs to; both dated so the row can say "from X (close dd-mm)
    # → as of dd-mm" instead of a bare percentage (2026-09-06 review, E4).
    basis_date: date | None = None
    as_of: date | None = None
    # The last day a trade still counts as following this call — 14 days
    # from its most recent affirmation (never past a stated event). The
    # user's own deadline, shown on the row and the Calendar (E2/E5).
    act_by: date | None = None
    # A call that is no order yet: the date its line waits for ("after the
    # 2026-12-10 print") and the first day a trade fits it. Null when it can
    # be done today.
    waits_for: date | None = None
    act_from: date | None = None
    # The line holds "only if …": the investor checks that before trading.
    conditional: bool = False
    # The adviser's line in two parts: the terms (dates, condition, money) and
    # the reason it closed with ("— because …"), "" when it gave none.
    terms: str = ""
    reason: str = ""
    ret_now_pct: float | None = None  # move while the call stood, latest close
    ret_90_pct: float | None = None   # move over the first 90 days (once elapsed)
    hit: bool | None = None  # buy: up = hit; trim/exit: down = hit
    # Benchmark-relative second verdict (audit #6): the same windows with the
    # stored benchmark's move subtracted, so a bull-market buy isn't a "hit"
    # for merely floating with the tide. Null when either series is
    # unresolvable over the window.
    excess_now_pct: float | None = None
    excess_90_pct: float | None = None
    hit_excess: bool | None = None  # buy: beat the benchmark; sell: it lagged
    # The single TA anchor the call's own wording stated ("toward sup
    # 78.40"), provenance-checked at extraction; null = the line stated none.
    level: float | None = None
    # The investor declined the call (WP5, decision D3), when and why — in
    # their own words. Stored facts; the row's status/outcome read
    # "declined" unless a trade on the call's side outranks it.
    declined_at: datetime | None = None
    declined_reason: str = ""
    # --- the dispute (WP5b) ---
    # The investor disputed the call (a flag, never a status): when, in
    # their words, and — once a Moves report answered under '## Investor
    # disputes' — the paragraph, the report that gave it and its stamp.
    disputed_at: datetime | None = None
    dispute: str = ""
    dispute_answer: str = ""
    dispute_answered_report_id: int | None = None
    dispute_answered_at: datetime | None = None
    # What the answering report did with the call, read from the record
    # (the call diff of that report against its predecessor, never the
    # model's own claim): kept | changed | stood_down | withdrawn. Null
    # while unanswered.
    dispute_outcome: str | None = None
    # --- the review desk's verdict (WP4, review U11) ---
    # What the latest CIO review said about this open call in its bottom
    # line — "agree" (the call is right as it stands) or "dispute" (the
    # moves desk should re-examine it) — with the line's own words, the
    # report and its stamp. Null when the latest review predates the call
    # or did not name it. Read from the report on every read, never stored.
    review_verdict: str | None = None
    review_verdict_text: str = ""
    review_report_id: int | None = None
    reviewed_at: datetime | None = None
    # The broker order standing behind the call (resting, or filled after
    # being placed in the window) — the Filled button links its
    # transaction to exactly this order. Null when none.
    order_id: int | None = None
    # Did the market trade at the anchor inside the follow window? Judged on
    # stored daily ranges (close fallback for rows without them). Null when
    # the call carries no level.
    level_offered: bool | None = None
    # Follow window closed unacted AND the anchor never printed: the setup
    # didn't trigger, so the call sits in its own bucket instead of ignored
    # (hit/returns still graded from the call date, like every row).
    never_offered: bool = False
    # How the line says the call is paid for ("cash", "MRK/HON exit
    # proceeds"), read from its stored wording on every read — the Today
    # table's funding column (2026-09-06 review, U1/M1). Empty when the
    # line states none.
    funding: str = ""
    # --- accountability (2026-09-06 review WP3: U4 / M3 / M5) ---
    # The day the investor acted: the first in-window trade on the call's
    # side, a filled order's fill day, or a resting order's placing day.
    # Null while unacted.
    acted_on: date | None = None
    # The judged move with the call's direction folded in — what following
    # was (acted) or would have been (unacted) worth; a sell-side call's
    # avoided fall counts positive. Null while unpriced.
    aligned_pct: float | None = None
    # Whose account the row sits on. "acted": followed, judged on its real
    # path. "order": a resting broker order answers it. "declined": the
    # investor said no, with a reason — decided, not forgotten; the cost or
    # benefit of that decision keeps accruing to the window's end in its own
    # bucket. "unacted": no action yet — inside the window, window closed,
    # or expired — the cost of not acting accrues here (the "not acting has
    # cost" tile). "untriggered": level-anchored and the anchor never
    # printed — the setup didn't fire, so not acting isn't ignoring.
    # "withdrawn": the adviser lapsed, stood down or reversed it.
    outcome: str = "unacted"
    # For an untriggered row: how far the market stayed from the anchor at
    # its closest approach inside the follow window, as % of the level
    # ("entry missed by 0.2%"). Null otherwise.
    level_gap_pct: float | None = None
    # One dated sentence per row, computed on read from the stored facts
    # (never stored — like every verdict): how the call stands or resolved
    # and what that was worth, with the price basis — "Followed 2 Sep ·
    # worth +3.1% since the call (from 100.00, close 25 Aug, to 4 Sep)",
    # "Unexecuted · cost so far −7.9% (…)". Shown on the row and in the
    # Monday recap.
    note: str = ""


class ScorecardKindSummary(BaseModel):
    """Per-lens accountability rollup over its extracted calls."""
    kind: str
    calls: int
    followed_pct: float | None = None  # yes + partial, over all calls
    buy_calls: int = 0   # buy/hold/watch side
    sell_calls: int = 0  # trim/exit side
    buy_scored: int = 0   # of buy_calls, how many have a verdict yet
    sell_scored: int = 0
    buy_hits: int = 0
    sell_hits: int = 0
    buy_hit_rate: float | None = None   # hits over SCORED calls, not all calls
    sell_hit_rate: float | None = None
    avg_buy_ret_pct: float | None = None   # avg subsequent move (90d or to date)
    avg_sell_ret_pct: float | None = None  # avoided move — negative is good


class ScorecardOverall(BaseModel):
    """The adviser's whole track record in a few numbers. The headline pair
    is direction-ALIGNED (a sell-side call's avoided fall counts positive):
    what following the advice was worth per call, against what the ignored
    advice would have been worth."""
    calls: int
    open_calls: int
    followed_calls: int  # yes + partial
    # Follow window CLOSED without action — calls still inside their window
    # are pending, counted in neither bucket. LAPSED proposals (abandoned by
    # their own lens before being entered) are excluded here too and counted
    # separately: the adviser walked away, the investor didn't ignore it.
    ignored_calls: int
    lapsed_calls: int = 0
    # Stood down by an explicit later hold — same walked-away bookkeeping.
    superseded_calls: int = 0
    # Level-anchored calls whose anchor never printed inside the follow
    # window: the setup didn't trigger, so not acting isn't ignoring —
    # excluded from the ignored bucket and the aligned averages.
    never_offered_calls: int = 0
    scored: int          # calls with a verdict (hit not null)
    hits: int
    hit_rate: float | None = None
    followed_avg_aligned_pct: float | None = None
    ignored_avg_aligned_pct: float | None = None
    # The benchmark-relative rollup (audit #6) and the symbol it was
    # measured against — hit_rate answers "was the direction right",
    # hit_rate_excess answers "did following beat just holding the market".
    benchmark: str = ""
    # The newest stored close any row's return runs to — the "as of" date
    # for the headline tiles.
    as_of: date | None = None
    scored_excess: int = 0
    hits_excess: int = 0
    hit_rate_excess: float | None = None
    # --- the accountability pair (2026-09-06 review WP3: U4 / M3) ---
    # When the record starts (its first call) — the sample-size caveat.
    record_since: date | None = None
    # "Acting was worth": followed_avg_aligned_pct over followed_calls,
    # dated from the first followed call.
    acting_since: date | None = None
    # "Not acting has cost": every UNACTED call whose setup triggered —
    # still inside its window, window closed, or judging window expired
    # (a never-offered anchor is out, as are calls the adviser withdrew) —
    # their direction-aligned average (positive = following would have
    # helped = what not acting has cost so far), how many, how many still
    # open, and since when. A superset of the ignored bucket: a call still
    # inside its window accrues here too, so an exit left unexecuted while
    # the price falls reads as a cost, not as a green tick.
    not_acting_calls: int = 0
    not_acting_open_calls: int = 0
    not_acting_avg_aligned_pct: float | None = None
    not_acting_since: date | None = None
    # --- the decided-against bucket (WP5, D3) ---
    # Calls the investor DECLINED with a reason: their own account, apart
    # from not-acting (a decision, not an omission) — the same
    # direction-aligned average (positive = following would have helped =
    # what declining has cost so far), how many, and since when.
    declined_calls: int = 0
    declined_avg_aligned_pct: float | None = None
    declined_since: date | None = None
    # --- accountability both ways (WP5b) ---
    # Disputes on record (raised and still flagged, or answered), how many
    # the Moves desk answered, and how many of those answers changed the
    # call (re-sized, stood down or withdrew it) — "You disputed 3 calls ·
    # 3 answered · the adviser changed 1".
    disputes_raised: int = 0
    disputes_answered: int = 0
    disputes_changed: int = 0


class ScorecardResponse(BaseModel):
    """The advice scorecard: every standing call, newest first, plus the
    overall track record, per-lens rollups and how many stored reports
    still await extraction."""
    calls: list[AdviceCallOut]
    summary: list[ScorecardKindSummary]
    overall: ScorecardOverall | None = None
    remaining_unextracted: int


class TodayQuote(BaseModel):
    """The cached quote behind a Today-table row: where the price is now and
    how far it sits from the call's anchor (positive = the anchor is above
    the price). Nulls when no quote resolved."""
    price: float | None = None
    currency: str = "USD"
    day_change_pct: float | None = None
    # "pre" | "post" when the price is an extended-hours print, else None.
    extended: str | None = None
    # % move from the current price to the anchor level; None without one.
    to_level_pct: float | None = None
    # The position behind a sell-side call — shares held and portfolio
    # weight — so the row can render the call as an order ticket ("SELL 12.5
    # MRK @ market", "trim to 3%" -> the shares that gets there). Null when
    # the name is not held.
    held_qty: float | None = None
    weight_pct: float | None = None


class TradeSlots(BaseModel):
    """The broker's free-trade allowance as a counter (2026-09-06 review,
    U6): how many of the period's slots the recorded trades have used, how
    many resting orders would use one more on filling, and when the
    allowance renews. Absent (null) until a budget is set in Settings."""
    budget: int
    used: int  # BUY + SELL transactions dated inside the period
    resting: int  # open orders — each fills into one more slot
    remaining: int  # budget - used - resting, floored at zero
    period_start: date
    renews_on: date  # the first day of the next period


class Earmark(BaseModel):
    """A buy-side open call the next deposit is earmarked for, most urgent first."""
    call_id: int
    ticker: str
    size_hint: str
    act_by: date | None = None
    waits_for: date | None = None
    act_from: date | None = None
    funding: str = ""


class NextCash(BaseModel):
    """New-cash earmarking (2026-09-06 review M7, WP6): the deposit plan from
    the Goal page — what is planned, what is still due this month, how far
    behind over the window — and the buy-side calls waiting for it. Null on
    the Today response when no monthly plan is set."""
    planned_monthly: float
    this_month_net: float = 0.0
    this_month_remaining: float = 0.0
    shortfall: float | None = None
    monthly_gap: float | None = None
    window_months: int = 0
    currency: str
    earmarks: list[Earmark] = []


class TodayResponse(BaseModel):
    """The call registry's live face (2026-09-06 review, U1/U2/M1): every
    OPEN standing call, most urgent first (act-by date, then ticker) —
    exactly the rows the Scorecard's Open list and the Calendar render,
    scored by the same read — plus one cached quote per name."""
    calls: list[AdviceCallOut]
    quotes: dict[str, TodayQuote]
    # The newest stored close any row's return runs to.
    as_of: date | None = None
    calls_total: int  # all-time rows on record — 0 means the book never opened
    remaining_unextracted: int
    # The free-trade counter (null until a budget is set in Settings).
    trade_slots: TradeSlots | None = None
    # The next deposit and what it is earmarked for (null without a plan).
    next_cash: NextCash | None = None


class LensMaterial(BaseModel):
    """Would the One Button run this lens now? `material` is the reason it
    would (a trade, a dispute, a new market day…), null when it would skip —
    then `note` is the skip's own wording ("Nothing material since … · open:
    …"). The Advisor page asks before a manual press that would only repeat
    a report (2026-09-06 review, M8)."""
    kind: str
    material: str | None = None
    note: str = ""


class MaterialResponse(BaseModel):
    lenses: list[LensMaterial]
    weekend: bool  # markets closed today — a run is the plan for the next session


class DeclineRequest(BaseModel):
    """The investor's answer to a call: declined, with the reason in their
    words (required — the reason is what the record and the lenses learn
    from; "not now" is a fine reason, an empty one is not a decision)."""
    reason: str = Field(min_length=1, max_length=300)

    @field_validator("reason")
    @classmethod
    def trimmed(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("A reason is required")
        return v


# ---------- the playbook and the conduct checks (2026-09-06 review M6 / U13, WP6) ----------


class PlaybookRow(BaseModel):
    """One holding's playbook line: stance · level that would change it ·
    next dated event · last reviewed · the open call's deadline."""
    ticker: str
    name: str = ""
    weight_pct: float | None = None
    # add | trim | exit | hold | watch — the latest Moves bottom line's
    # action word on the name; null when it did not name it.
    stance: str | None = None
    stance_text: str = ""  # the line itself
    stance_report_id: int | None = None
    stance_at: datetime | None = None
    # anchor (the open call's ⚓) | invalidation | zone (low; zone_high set)
    level_kind: str | None = None
    level: float | None = None
    zone_high: float | None = None
    next_event: str | None = None
    next_event_date: date | None = None
    last_review_kind: str | None = None
    last_review_at: datetime | None = None
    open_call_id: int | None = None
    open_call_action: str | None = None
    act_by: date | None = None
    waits_for: date | None = None  # the open call is no order before this day
    act_from: date | None = None


class PlaybookResponse(BaseModel):
    rows: list[PlaybookRow]
    moves_report_id: int | None = None
    moves_at: datetime | None = None


class ConductCheck(BaseModel):
    key: str  # round_trip | small_adds | chasing | disposition | churn | fee_drag
    label: str
    level: str  # ok | notice | warn
    detail: str
    tickers: list[str] = []


class ConductReport(BaseModel):
    """The journal's conduct audit as live checks over the last window of
    the trade log, plus what the next trade on each name would trigger."""
    window_days: int
    since: date
    trades: int
    currency: str
    min_trade_amount: float | None = None
    checks: list[ConductCheck]
    next_trade_flags: dict[str, list[str]] = {}


# ---------- the shadow book (2026-09-06 review M9, WP6) ----------


class ShadowPoint(BaseModel):
    """One day of the two books, both TWR indexed to 100 at inception:
    the real portfolio, the book that followed every call, the benchmark."""
    date: date
    portfolio: float
    shadow: float | None = None
    benchmark: float | None = None


class ShadowApplied(BaseModel):
    """A call the shadow book applied: the synthetic trade on the call day
    at the call's basis price."""
    call_id: int
    ticker: str
    action: str
    day: date
    quantity: float
    price: float
    currency: str
    size_hint: str


class ShadowSkipped(BaseModel):
    call_id: int
    ticker: str
    action: str
    reason: str


class ShadowBookResponse(BaseModel):
    points: list[ShadowPoint] = []
    applied: list[ShadowApplied] = []
    skipped: list[ShadowSkipped] = []
    since: date | None = None  # the record's first call — the comparison window
    actual_pct: float | None = None
    shadow_pct: float | None = None
    benchmark_pct: float | None = None
    benchmark: str = ""
    calls: int = 0
    # "With advice +2.1% vs without +0.4% since 3 Aug — 9 of 14 calls applied…"
    summary: str


class DisputeRequest(BaseModel):
    """The investor's dispute on a standing call: disagreement in their
    words, demanding an answer from the next Moves report (WP5b). Not a
    closure — the call stands and keeps scoring."""
    text: str = Field(min_length=1, max_length=500)

    @field_validator("text")
    @classmethod
    def trimmed(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("Say what you dispute")
        return v


def _clean_ticker(v: str | None) -> str | None:
    v = (v or "").strip().upper()
    return v or None


class InvestorNoteCreate(BaseModel):
    """Advise the adviser (WP5b): a dated note — on one name, on one of the
    investor's themes, or on the portfolio — that the next report must
    acknowledge. ticker and theme_id are exclusive (the router refuses both)."""
    ticker: str | None = Field(None, max_length=20)
    theme_id: int | None = None
    text: str = Field(min_length=1, max_length=1000)
    # A standing note binds like the policy and rides every digest until
    # archived; a plain one is listed once per lens.
    standing: bool = False

    @field_validator("ticker")
    @classmethod
    def ticker_clean(cls, v: str | None) -> str | None:
        return _clean_ticker(v)

    @field_validator("text")
    @classmethod
    def text_trimmed(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("The note needs some words")
        return v


class InvestorNoteUpdate(BaseModel):
    """Edit a note's words or standing flag, or archive/unarchive it —
    only the fields sent change."""
    text: str | None = Field(None, min_length=1, max_length=1000)
    standing: bool | None = None
    archived: bool | None = None

    @field_validator("text")
    @classmethod
    def text_trimmed(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = " ".join(v.split())
        if not v:
            raise ValueError("The note needs some words")
        return v


class InvestorNoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    created_at: datetime
    ticker: str | None = None
    text: str
    standing: bool = False
    # The FIRST report whose digest carried the note, and its lens.
    acknowledged_report_id: int | None = None
    acknowledged_at: datetime | None = None
    acknowledged_kind: str | None = None
    # Every lens that has carried it ("review", "moves", …).
    acknowledged_kinds: list[str] = []
    archived_at: datetime | None = None
    # For a note on one name or on a theme: what the acknowledging reports
    # did about it, read from the call record — "opened" (a call on the
    # ticker, or on any member of the theme, first made by one of them),
    # "affirmed" (a standing call re-stated by one), "none" (acknowledged,
    # no call), null while unacknowledged or for a portfolio-level note.
    call_outcome: str | None = None
    # A note on one of the investor's themes (0034): its id, and its
    # current name and colour slot — both null once the theme is deleted.
    theme_id: int | None = None
    theme_name: str | None = None
    theme_color: int | None = None


class InvestorNotesResponse(BaseModel):
    notes: list[InvestorNoteOut]  # open first (newest first), then archived


class RecapItem(BaseModel):
    """One thing that happened to a call inside the recap week."""
    call_id: int
    ticker: str
    name: str | None = None
    action: str
    # opened | followed | order_placed | declined | lapsed | stood_down |
    # reversed | window_closed (follow window ran out unacted) | expired
    # (judging window closed)
    event: str
    day: date
    status: str
    aligned_pct: float | None = None
    note: str = ""


class RecapResponse(BaseModel):
    """The Monday recap (2026-09-06 review WP3: M5): what happened to the
    calls over one Monday-to-Sunday week — opened, followed, lapsed, stood
    down, reversed, windows closed — each with its dated note, plus where
    the record stands (the accountability pair and the still-open book).
    Computed on read from the scorecard; the default week is the most
    recent one whose Sunday has arrived."""
    week_start: date
    week_end: date
    generated_on: date
    counts: dict[str, int]
    items: list[RecapItem]
    open_calls: int
    unacted_open_calls: int
    unacted_open_avg_aligned_pct: float | None = None
    acting_calls: int = 0
    acting_avg_aligned_pct: float | None = None
    acting_since: date | None = None
    not_acting_calls: int = 0
    not_acting_avg_aligned_pct: float | None = None
    as_of: date | None = None
    calls_total: int = 0
    # The recap in one paragraph, machine-made from the numbers above.
    summary: str


class ExtractCallsRequest(BaseModel):
    """Optional cap on one backfill run — omitted, the background job works
    through the whole backlog."""
    limit: int | None = Field(default=None, ge=1, le=100)


class ExtractStatus(BaseModel):
    """Live progress of the scorecard's background extraction backfill —
    in-memory like the sweep status; poll GET /api/advisor/scorecard/extract."""
    running: bool
    state: str  # idle | running | done | stopped | error
    total: int
    done: int
    new_calls: int
    remaining_unextracted: int
    message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    stop_requested: bool = False


# ---------- Discovery (opportunity funnel) ----------

class CandidateOut(BaseModel):
    """A machine-sourced discovery candidate with its sourcing evidence."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    ticker: str
    name: str
    source: str  # "gap" | "consequence"
    theme: str
    thesis: str
    evidence_url: str
    evidence_title: str
    # The deep-research write-up (chain / fills / numbers / bear case /
    # check-first); None on pre-rework candidates and failed research passes.
    rationale: str | None = None
    last_price: float | None  # quote at discovery time (the validation proof)
    currency: str
    sector: str  # market-data sector, for grouping the pool ("" if unresolved)
    # Hard facts captured at scan time (nullable — thin listings lack them).
    market_cap: float | None = None
    pe_ratio: float | None = None
    dividend_yield_pct: float | None = None
    week52_low: float | None = None
    week52_high: float | None = None
    status: str  # "new" | "promoted" | "dismissed"
    dismiss_reason: str | None = None  # taste signal (see discovery.DISMISS_REASONS)
    created_at: datetime
    resolved_at: datetime | None


class CandidateSummaryOut(BaseModel):
    """A candidate in the Discovery list: every CandidateOut field in the
    same order, except the deep-research write-up, which is most of the
    list's weight and loads per candidate (GET /api/discovery/{id}) when its
    card is opened. ``has_rationale`` stands in its place: whether there is
    a write-up to load."""
    model_config = ConfigDict(from_attributes=True)
    id: int
    ticker: str
    name: str
    source: str
    theme: str
    thesis: str
    evidence_url: str
    evidence_title: str
    has_rationale: bool
    last_price: float | None
    currency: str
    sector: str
    market_cap: float | None = None
    pe_ratio: float | None = None
    dividend_yield_pct: float | None = None
    week52_low: float | None = None
    week52_high: float | None = None
    status: str
    dismiss_reason: str | None = None
    created_at: datetime
    resolved_at: datetime | None


class CandidateQuote(BaseModel):
    """Live view of one pending candidate, served by GET /api/discovery/quotes
    (split from the pool GET so a big pool renders before its market fetch)."""
    id: int
    ticker: str
    live_price: float
    since_discovery_pct: float | None = None  # None when no discovery price stored


class DiscoveryQuotesResponse(BaseModel):
    """Quotes for the pending pool; quoteless/offline tickers are absent."""
    quotes: list[CandidateQuote]


class DismissRequest(BaseModel):
    """Optional body for dismissing a candidate: why. The reason feeds future
    scan planning ("avoid more of this pattern"), so it's an enum, not prose."""
    reason: Literal["cant_buy", "weak_thesis", "duplicate_theme", "not_now"] | None = None


class DiscoveryResponse(BaseModel):
    """The candidate pool plus integration state, so the UI can explain setup."""
    candidates: list[CandidateOut]
    web_enabled: bool
    llm_enabled: bool
    llm_ready: bool


class DiscoverySummaryResponse(BaseModel):
    """GET /api/discovery: the pool as DiscoveryResponse has it, each
    candidate without its research text (see CandidateSummaryOut)."""
    candidates: list[CandidateSummaryOut]
    web_enabled: bool
    llm_enabled: bool
    llm_ready: bool


class DiscoveryRunResult(BaseModel):
    """Counts from one discovery scan (plan -> search -> triage -> validate
    -> deep-research -> store)."""
    queries: int
    proposed: int  # triage picks before the known/duplicate filter
    skipped_known: int
    shortlisted: int  # research slots filled (angles interleaved, capped)
    researched: int  # finalists whose deep-research rationale succeeded
    dropped_invalid: int
    added: int


# ---------- Daily brief (Dashboard morning digest) ----------

class DailyBriefOut(BaseModel):
    """One stored daily brief — broad tape + owned sectors, prose."""
    model_config = ConfigDict(from_attributes=True)

    id: int
    date: date
    created_at: datetime
    model: str
    content: str


class DailyBriefResponse(BaseModel):
    """The requested (or latest) brief plus integration state and the
    stored history's dates, so the card can explain setup and offer
    past days."""
    brief: DailyBriefOut | None
    dates: list[date]
    llm_enabled: bool
    llm_ready: bool


# ---------- One Button (full-pipeline orchestration) ----------

class LlmRunRequest(BaseModel):
    """Optional launch options for the LLM background jobs."""
    # Internal width: tickers (sweep) / lenses in flight. Defaults to the
    # full width; 1 = strict single-call.
    workers: int = Field(8, ge=1, le=8)


class OrchestratorStep(BaseModel):
    """Per-step progress inside a One Button run."""
    key: str  # sweep | brief | discovery | review | moves | journal
    label: str
    status: str  # pending | running | done | error | skipped
    # Success summary — or, on a skipped skip-aware step, the reason
    # ("Nothing material since …"); None on stop-path skips.
    detail: str | None
    error: str | None


class OrchestratorLastRun(BaseModel):
    """The most recent completed run's outcome, persisted in settings so it
    survives backend restarts — the panel shows when the chain last ran and
    how each step ended even days later."""
    state: str  # done | done_with_warnings | stopped | error
    message: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    workers: int = 1
    steps: list[OrchestratorStep] = []


class OrchestratorStatus(BaseModel):
    """Progress of the One Button chain (one long background job)."""
    running: bool
    state: str  # idle | running | done | done_with_warnings | stopped | error
    started_at: str | None
    finished_at: str | None
    current_step: str | None
    message: str | None
    workers: int = 1  # internal width (1 = strict single-call)
    steps: list[OrchestratorStep]
    sweep_completed: int
    sweep_total: int
    sweep_ticker: str | None  # joined in-flight tickers ("A, B, C")
    # A stop was requested but hasn't landed yet (the in-flight step must
    # finish first) — lets the UI keep showing "stopping" across a reload.
    stop_requested: bool = False
    # Attached when no run is in flight: the persisted outcome of the last
    # completed run (None until a first run ever finishes).
    last_run: OrchestratorLastRun | None = None


# ---------- Portfolio (computed) ----------

class Holding(BaseModel):
    ticker: str
    name: str = ""
    # Quote currency of the ticker; avg_cost/cost_basis/last_price are native.
    # market_value converts at the current rate; cost_basis_base converts each
    # lot at its purchase-date rate, so unrealized_pnl = price_pnl + fx_pnl.
    currency: str = "USD"
    quantity: float
    avg_cost: float
    cost_basis: float
    fx_rate: float | None = None
    cost_basis_base: float | None = None
    last_price: float | None = None
    # The last completed regular-session close (pence-normalized) and which
    # session last_price came from: "pre" | "regular" | "post" | "closed" |
    # None (underivable). During pre/post, last_price IS the extended print —
    # price vs last_close is the extended-hours move, while day_change_pct
    # keeps its anchor on prev_close (vs yesterday); once the session is
    # closed it is the official close vs prev_close (the last completed
    # session's move, not a stale after-hours print against it).
    last_close: float | None = None
    session: str | None = None
    # What kind of print last_price is — "pre" | "post" — even when stale
    # (a weekend still flags Friday's after-hours print); None for a
    # regular-session print or one equal to last_close.
    extended: str | None = None
    market_value: float | None = None
    day_change_pct: float | None = None
    unrealized_pnl: float | None = None
    unrealized_pnl_pct: float | None = None
    price_pnl: float | None = None  # price moves, valued at today's FX rate
    fx_pnl: float | None = None     # FX moves on the invested cost
    # Money-weighted return of the position's current episode (flows since
    # it was last flat + current value; earlier round-trips stay in the
    # summary figure). Annualized only when held a year or more; younger
    # positions report the cumulative period return instead
    # (xirr_annualized says which). None when unpriced or held under a day.
    xirr_pct: float | None = None
    xirr_annualized: bool = False
    weight_pct: float | None = None
    sector: str = ""
    # The share's price change over 1 week, 1 month and the year to date, in
    # percent, from stored closes only (no network; adjusted for splits and
    # usually dividends); null when stale or the
    # history is too short. The price move, not the owner's return.
    return_1w: float | None = None
    return_1m: float | None = None
    return_ytd: float | None = None
    # Next known report date (YYYY-MM-DD) from the Alpha Vantage calendar
    # cache; null when unknown (no key, EU listing, or nothing scheduled).
    next_earnings: str | None = None


class PortfolioSummary(BaseModel):
    base_currency: str = "USD"
    total_value: float
    total_cost_basis: float
    unrealized_pnl: float
    unrealized_pnl_pct: float
    # Exact split of unrealized_pnl (priced holdings): what the assets did
    # vs what the currencies did to the invested cost.
    unrealized_price_pnl: float = 0.0
    unrealized_fx_pnl: float = 0.0
    realized_pnl: float
    dividends: float
    # Money-weighted return (XIRR) over the whole history — closed positions
    # and dividends included, unpriced holdings excluded. Annualized only
    # once the history spans a year; cumulative before that.
    xirr_pct: float | None = None
    xirr_annualized: bool = False
    xirr_since: date | None = None
    # Derived uninvested cash (None when no flows recorded or FX missing);
    # attached by the summary endpoint so the dashboard headline can show
    # holdings + cash like the broker does.
    cash_total: float | None = None
    day_change: float
    day_change_pct: float
    holdings_count: int
    # Holdings with no live price/FX — excluded from the totals above.
    unpriced_count: int = 0
    unpriced_tickers: list[str] = []
    # Names with realized P&L or dividends in a currency that has no exchange
    # rate right now: those amounts are left out of the two totals (and their
    # trades out of the XIRR when no stored rate exists either).
    unconverted_tickers: list[str] = []


class QuoteRefreshResult(BaseModel):
    """The dashboard ↻ button's receipt: how many symbols (tickers,
    benchmark and FX pairs) were force-fetched live."""
    refreshed: int


class HistoryPoint(BaseModel):
    date: date
    value: float
    cost_basis: float
    benchmark: float | None = None
    # Cumulative net external cash (deposits − withdrawals) in base, each
    # flow converted at its own date's rate. None when no flows are
    # recorded or a flow's currency can't be converted (line absent).
    net_deposited: float | None = None


class PerformancePoint(BaseModel):
    """Time-weighted return indices (start = 100), deposits excluded."""
    date: date
    portfolio: float
    benchmark: float | None = None


class QuoteOut(BaseModel):
    ticker: str
    price: float | None
    currency: str
    name: str = ""


class PastCloseOut(BaseModel):
    """What a share closed at on a past day, to prefill a trade of that day.
    ``day`` is the session the close is from (the one before, for a weekend or
    a holiday); every field but the ticker and the currency is null when there
    is none."""
    ticker: str
    day: date | None = None
    price: float | None = None
    currency: str
    # The later splits this price is from before of ("10-for-1"), and those
    # the book already includes, so that the price does too.
    before_splits: list[str] = []
    after_splits: list[str] = []


class KnownTickers(BaseModel):
    holdings: list[str]
    watchlist: list[str]


class AllocationSlice(BaseModel):
    label: str
    value: float
    pct: float


# ---------- Share card ----------

class SharePoint(BaseModel):
    date: date
    you: float                    # TWR index, 100 at period start
    bench: float | None


class ShareSector(BaseModel):
    name: str
    weight_pct: float             # of current portfolio value (0 if exited)
    move_pp: float | None         # contribution to the period return, pp


class ShareHoldingValue(BaseModel):
    ticker: str
    value: float                  # base currency


class ShareDay(BaseModel):
    date: date
    amount: float                 # base currency


class ShareBucket(BaseModel):
    """One calendar slice of the period, for the you-vs-benchmark bars."""
    label: str                    # "Jan" / "W32" / "2026"
    you_pct: float                # the slice's own return, %
    bench_pct: float | None


class ShareCardData(BaseModel):
    """Everything both share-card tiers draw from. The percent tier's
    template must consume ONLY the percent/point fields (twr/bench/series/
    sector weights+moves) — the euro fields below `total_value` exist for
    the full tier alone; keeping them out of the percent template is the
    redaction boundary."""
    base_currency: str
    benchmark: str
    period: str                   # 1m | ytd | 1y | max
    period_label: str
    since: date                   # first transaction
    as_of: date                   # last priced day
    twr_pct: float
    bench_pct: float | None
    # Money-weighted twin over the same window (annualized only when the
    # window spans a year — _mwr_pct's convention). A ratio, so the
    # percent tier may show it.
    mwr_pct: float | None = None
    mwr_annualized: bool = False
    series: list[SharePoint]
    sectors: list[ShareSector]    # weight-desc
    # Calendar-sliced period returns, you vs benchmark — the percent
    # tier's bars strip. Slices chain multiplicatively to the headline
    # TWR/bench figures by construction. Ratios only, so %-tier safe.
    buckets: list[ShareBucket]
    bucket_unit: str              # week | month | year
    # ---- full tier only ----
    total_value: float
    period_pnl: float             # market move over the period, flows stripped
    dividends: float              # received in the period
    fees: float                   # paid in the period
    best_day: ShareDay | None
    worst_day: ShareDay | None
    holdings: list[ShareHoldingValue]  # value-desc, priced only


# ---------- Cash positions (derived ledger) ----------

class CashPosition(BaseModel):
    currency: str
    balance: float                  # native currency
    balance_base: float | None      # converted at the current rate
    flows_in: float                 # deposits, interest, rewards
    flows_out: float                # withdrawals
    invested: float                 # buy cost incl. fees
    proceeds: float                 # sell proceeds net of fees
    dividends: float
    # Resting open orders against this currency: a BUY earmarks cash until
    # it fills (quantity × limit/stop price), a SELL will add cash when it
    # does. Market orders can't be sized and are left out of both.
    reserved: float = 0.0
    incoming: float = 0.0
    free: float = 0.0               # balance − reserved


class CashReport(BaseModel):
    base_currency: str
    positions: list[CashPosition]
    total_base: float | None        # None when any balance can't be converted
    total_free_base: float | None = None  # same, net of order reservations
    # False when no deposits/withdrawals are recorded — balances would only
    # reflect trades and be meaningless, so the UI should prompt for an import.
    has_flows: bool


# ---------- CSV import ----------

class ImportRequest(BaseModel):
    content: str
    # Broker ticker -> Yahoo Finance ticker overrides, applied on commit.
    mapping: dict[str, str] = {}


class ImportRow(BaseModel):
    ticker: str
    type: TxType
    date: date
    quantity: float
    price: float
    fees: float
    currency: str


class ImportPreview(BaseModel):
    transactions: list[ImportRow]
    counts: dict[str, int]
    cash_flow_count: int
    warnings: list[str]
    suggested_mapping: dict[str, str]


class ImportResult(BaseModel):
    imported: int
    skipped_duplicates: int
    imported_cash_flows: int
    skipped_duplicate_flows: int
    warnings: list[str]


class SymbolMatch(BaseModel):
    """One row of GET /api/search."""
    symbol: str
    name: str = ""
    exchange: str = ""
    type: str = ""


class SymbolCheck(BaseModel):
    """GET /api/search/check: whether the app can price this symbol."""
    ticker: str
    known: bool | None  # None = could not be asked
    suggestions: list[SymbolMatch] = []


# ---------- What moved it (stage 10, E3) ----------

class ContributionRow(BaseModel):
    ticker: str
    contribution_pp: float          # points of the period's time-weighted return


class ContributionReport(BaseModel):
    """Each ticker's share of the period's time-weighted return. The rows
    (dividends included, closed positions included) add up to `twr_pct`, which
    is the Dashboard chart's return for the same window."""
    base_currency: str
    anchor: date | None             # the close the window measures from
    as_of: date | None              # the last priced day
    twr_pct: float | None           # None: nothing measurable in the window
    sum_pp: float                   # the rows' sum (equals twr_pct, to rounding)
    contributions: list[ContributionRow]   # biggest gain first
    unpriced: list[str]             # no price history: outside the return, so outside this


# ---------- Deposit split (stage 10, E6) ----------

class DepositName(BaseModel):
    ticker: str
    weight_pct: float               # of the priced book, as the Risk page shows it


class DepositTheme(BaseModel):
    id: int | None
    name: str
    color: int
    cap_pct: float | None
    before_pct: float               # the Risk page's figure for this theme
    after_pct: float                # after the deposit, if it goes as split here
    amount: float                   # of the deposit, base currency
    names: list[DepositName]        # held members with their current weights, largest first
    unpriced: list[str]


class DepositSplit(BaseModel):
    """Arithmetic from the caps, not advice."""
    base_currency: str
    amount: float
    total_before: float             # priced holdings, cash left out
    total_after: float
    has_caps: bool
    themes: list[DepositTheme]      # themes that got money first, then the rest
    leftover: float                 # no capped theme has room for this
