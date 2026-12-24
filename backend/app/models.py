import enum
from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class TxType(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"
    DIVIDEND = "DIVIDEND"
    # Company stock grant (vested RSUs): shares arrive at a vest price that
    # sets the cost basis, but NO cash leaves the ledger — everywhere else
    # (position, invested capital, XIRR, since-%) it behaves like a buy of
    # capital contributed in kind. Never a trading decision: it can't match
    # an order, follow an advisor call, or count in the conduct audit.
    RSU = "RSU"


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    type: Mapped[TxType] = mapped_column(Enum(TxType))
    date: Mapped[date] = mapped_column(Date)
    # For BUY/SELL: number of shares. For DIVIDEND: ignored (use total_amount).
    quantity: Mapped[float] = mapped_column(Float, default=0.0)
    # For BUY/SELL: price per share. For DIVIDEND: total cash received.
    price: Mapped[float] = mapped_column(Float, default=0.0)
    fees: Mapped[float] = mapped_column(Float, default=0.0)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    # The advisor call this trade answers (the Filled button, 2026-09-10):
    # an explicit link the scorecard honors whatever the trade's calendar
    # date — like open_orders.advice_call_id, the investor's click is the act.
    advice_call_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)


class OpenOrder(Base):
    """A resting order at the broker (limit, stop, or market-at-open),
    recorded by hand so the app — and the advisor digest — knows what's
    already in motion. Lifecycle is manual with one assist: when a
    transaction lands for a ticker+side
    that has exactly ONE open order, that order is auto-marked filled and
    linked. Cancelled/filled rows are kept as history; scorecard follow
    logic counts open and filled orders (never cancelled ones) as acting on
    a call."""
    __tablename__ = "open_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    side: Mapped[str] = mapped_column(String(4))  # BUY | SELL
    order_type: Mapped[str] = mapped_column(String(6), default="limit")  # limit | stop | market
    quantity: Mapped[float] = mapped_column(Float)
    # Trigger price for stops; None for market orders, which take whatever
    # the (next) open trades at.
    limit_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Quote currency at creation (GBp normalized to GBP like everywhere else).
    currency: Mapped[str] = mapped_column(String(10), default="")
    placed_at: Mapped[date] = mapped_column(Date)  # the day the order went to the broker
    notes: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(10), default="open", index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    filled_transaction_id: Mapped[int | None] = mapped_column(nullable=True)
    # The advisor call this order was placed to answer (0028, the Placed
    # button) — provenance for the row and the call's note. App-managed
    # link like filled_transaction_id; NULL for hand-recorded orders, which
    # keep matching calls by ticker + side + follow window as before.
    advice_call_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    # Text, not a short varchar: settings hold webhook URLs and small JSON
    # records (e.g. the One Button's last-run summary), not just flags.
    value: Mapped[str] = mapped_column(Text)


class WatchlistItem(Base):
    __tablename__ = "watchlist"
    __table_args__ = (UniqueConstraint("ticker", name="uq_watchlist_ticker"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20))
    target_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    added_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    # The entry discipline as numbers (0028; 2026-09-06 review U12): the buy
    # zone [low, high] the name is worth entering in, the level below which
    # the thesis is void, and the next dated catalyst — the three facts the
    # Moves lens keys on, which used to live cut off inside the notes. All
    # optional and the user's own; the digest carries them per name.
    zone_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    zone_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    invalidation: Mapped[float | None] = mapped_column(Float, nullable=True)
    next_event: Mapped[str] = mapped_column(Text, default="")
    next_event_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class Theme(Base):
    """The investor's named themes (0033, 2026-11-01) — the cross-sector
    groupings sector taxonomy can't see (photonics lands in Technology,
    defence in Industrials). Each theme may carry a cap on its share of the
    book; the Risk page, the Dashboard and every advisor digest measure the
    same numbers. Replaces the single risk cluster of Settings
    (risk_cluster_name / _tickers / _cap_pct), which 0033 carried over as
    the first theme."""
    __tablename__ = "themes"
    __table_args__ = (UniqueConstraint("name", name="uq_themes_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    cap_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    # Index into the frontend's theme palette, picked on create (the least
    # used slot) so a theme keeps its colour when another is deleted.
    color: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )


class TickerTheme(Base):
    """A ticker's theme — at most one per ticker (the ticker is the key), so
    the themes partition the book the way sectors do. Keyed by ticker, not
    by watchlist row or holding: the theme stays when a watched name is
    bought or leaves the watchlist."""
    __tablename__ = "ticker_themes"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    theme_id: Mapped[int] = mapped_column(
        ForeignKey("themes.id", ondelete="CASCADE"), index=True
    )


class PriceBar(Base):
    """Local store of daily closes, so charts and analytics survive Yahoo
    outages and only deltas are ever fetched. low/high (nullable — rows
    predating 0023 and same-day quote captures don't have them) exist for
    the scorecard's was-the-level-offered check, which falls back to the
    close when they're missing; every other consumer reads closes only."""
    __tablename__ = "price_history"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    close: Mapped[float] = mapped_column(Float)
    low: Mapped[float | None] = mapped_column(Float, nullable=True)
    high: Mapped[float | None] = mapped_column(Float, nullable=True)


class TickerMeta(Base):
    """A ticker's quote currency as Yahoo last reported it, kept as reported
    ('GBp' stays 'GBp': the unit is the point). fx reads it after Yahoo's own
    info and before the exchange-suffix guess, so offline paths and moments
    without info know whether a London listing quotes in pence, pounds or
    dollars. Written by fx.save_reported from the 15-minute refresh, only
    for a new or changed value. FX pair symbols get no row."""
    __tablename__ = "ticker_meta"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    currency: Mapped[str] = mapped_column(String(8))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )


class DividendEvent(Base):
    """One dividend of a ticker as Yahoo lists it (0040): the ex-date and the
    amount per share. The amount is kept as Yahoo gives it: in the ticker's
    quote unit (pence for a London listing quoted in GBp) and on today's split
    basis. ``currency`` is set only when Yahoo names one for the dividend
    itself (a company that pays in another currency than it trades in); ""
    means the ticker's quote currency. Written by the daily read of
    services/actions.py and read offline by everything else: a page never
    asks Yahoo for this."""
    __tablename__ = "dividend_events"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    ex_date: Mapped[date] = mapped_column(Date, primary_key=True)
    amount: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8), default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )


class SplitEvent(Base):
    """One split of a ticker as Yahoo lists it (0040): the day it took effect
    and the ratio, shares after / shares before (2 = 2-for-1, 0.5 = a 1-for-2
    reverse split). Yahoo also lists some spin-offs and share consolidations
    here with a ratio close to 1."""
    __tablename__ = "split_events"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    date: Mapped[date] = mapped_column(Date, primary_key=True)
    ratio: Mapped[float] = mapped_column(Float)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )


class DividendDecision(Base):
    """What the owner did with a suggested dividend (0040), one row per
    ticker and ex-date: ``confirmed`` (the DIVIDEND transaction it created is
    ``transaction_id``; the suggestion stays answered however that row is
    edited later, and comes back only when the row is deleted) or
    ``dismissed``. No row = still to confirm. The unique key is what makes a
    double click or a second tab create one transaction."""
    __tablename__ = "dividend_decisions"
    __table_args__ = (
        UniqueConstraint("ticker", "ex_date", name="uq_dividend_decisions_ticker_ex_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    ex_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(10))  # confirmed | dismissed
    # App-managed link (no FK, like every cross-table ref here).
    transaction_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    decided_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )


class SplitDecision(Base):
    """A split the owner applied to the book or dismissed (0040). ``applied``
    rows are written by corporate_actions.apply_split, whether the split came
    from an offer on the holding row or from the manual form, so the same
    split is never offered or applied twice; ``dismissed`` rows remember an
    offer the owner turned down. The unique key refuses a second identical
    apply (a double click)."""
    __tablename__ = "split_decisions"
    __table_args__ = (
        UniqueConstraint(
            "ticker", "effective_date", "ratio", name="uq_split_decisions_ticker_date_ratio"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    effective_date: Mapped[date] = mapped_column(Date)
    ratio: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String(10))  # applied | dismissed
    decided_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )


class ActionCheck(Base):
    """When a ticker's dividends and splits were last read from Yahoo (0040):
    ``checked_at`` is the last attempt, ``fetched_at`` the last one that got
    an answer, ``error`` what the last failed attempt said ("" after a good
    one). The daily read uses these, not a clock in memory, so a restart
    never makes it ask Yahoo again."""
    __tablename__ = "action_checks"

    ticker: Mapped[str] = mapped_column(String(20), primary_key=True)
    checked_at: Mapped[datetime] = mapped_column(DateTime)
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    error: Mapped[str] = mapped_column(Text, default="", server_default="")


class Snapshot(Base):
    """Daily record of the portfolio's computed value (audit trail)."""
    __tablename__ = "snapshots"

    date: Mapped[date] = mapped_column(Date, primary_key=True)
    currency: Mapped[str] = mapped_column(String(3))
    total_value: Mapped[float] = mapped_column(Float)
    cost_basis: Mapped[float] = mapped_column(Float)


class GoalPlan(Base):
    """The savings plan as it stood when it was set (2026-09-14): the wealth it
    started from, the contribution and return it assumed, the target and its
    date, and the ETA it implied. ONE row — the plan in force; a changed plan
    replaces it (no history). The anchor is what
    makes "plan vs actual" possible: a projection re-anchored to today's
    wealth can never be behind itself."""
    __tablename__ = "goal_plans"
    # One anchor per plan per day: two concurrent first reads of the page
    # cannot both anchor the same plan (target_date is "" when unset, since
    # NULLs are distinct to a unique constraint).
    __table_args__ = (
        UniqueConstraint(
            "anchored_on", "contribution", "expected_return_pct", "target_amount", "target_date",
            "schedule",
            name="uq_goal_plans_same_day",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    anchored_on: Mapped[date] = mapped_column(Date, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    currency: Mapped[str] = mapped_column(String(3))
    wealth: Mapped[float] = mapped_column(Float)  # total wealth at the anchor
    contribution: Mapped[float] = mapped_column(Float)  # the plan's monthly amount (its last step)
    # The contribution schedule (2026-09-14 evening, migration 0032): JSON
    # [{"from": "YYYY-MM-DD", "monthly": x}, ...] from the start — the
    # earlier cadences, then the current amount; "" on rows from before
    # (one step at `contribution` from the start).
    schedule: Mapped[str] = mapped_column(Text, default="", server_default="")
    expected_return_pct: Mapped[float] = mapped_column(Float)
    target_amount: Mapped[float] = mapped_column(Float)
    target_date: Mapped[str] = mapped_column(String(7), default="")  # YYYY-MM or ""
    plan_source: Mapped[str] = mapped_column(String(12))  # monthly | target_date
    eta_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eta_date: Mapped[str | None] = mapped_column(String(7), nullable=True)


class GoalEtaLog(Base):
    """One row per calendar month (2026-09-14): what the Goal page forecast
    that month — wealth, the plan and the average pace, the ETA at each —
    written by the daily maintenance pass and when a plan is anchored, so
    the forecast has a track record instead of being redrawn from today."""
    __tablename__ = "goal_eta_log"

    month: Mapped[str] = mapped_column(String(7), primary_key=True)  # YYYY-MM
    logged_on: Mapped[date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    wealth: Mapped[float] = mapped_column(Float)
    target_amount: Mapped[float] = mapped_column(Float)
    planned_monthly: Mapped[float | None] = mapped_column(Float, nullable=True)
    pace_monthly: Mapped[float | None] = mapped_column(Float, nullable=True)
    eta_plan_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eta_plan_date: Mapped[str | None] = mapped_column(String(7), nullable=True)
    eta_pace_months: Mapped[int | None] = mapped_column(Integer, nullable=True)
    eta_pace_date: Mapped[str | None] = mapped_column(String(7), nullable=True)


# What an outside asset is (0041). A debt counts negative in the Goal's wealth:
# its value is stored as the positive amount owed and subtracted.
OTHER_ASSET_KINDS = ("savings", "pension", "property", "other", "debt")


class OtherAsset(Base):
    """An asset or a debt held outside the broker (0041): savings, a pension,
    a flat, a loan. Counts in the Goal's total wealth only — never in the
    Dashboard, returns, risk or the advisor's digest. Its worth lives in
    OtherAssetValue rows."""
    __tablename__ = "other_assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(16))  # one of OTHER_ASSET_KINDS
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class OtherAssetValue(Base):
    """What an outside asset was worth on a day (0041), in the asset's own
    currency and always a positive number (a debt's value is the amount owed).
    The latest value on or before a day is the asset's worth on that day.
    One value per asset per date. App-managed link to the asset, no FK, like
    every cross-table ref here."""
    __tablename__ = "other_asset_values"
    __table_args__ = (
        UniqueConstraint("asset_id", "date", name="uq_other_asset_values_asset_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(Integer, index=True)
    date: Mapped[date] = mapped_column(Date)
    value: Mapped[float] = mapped_column(Float)


class AlertRule(str, enum.Enum):
    PRICE_ABOVE = "PRICE_ABOVE"    # price >= threshold (quote currency)
    PRICE_BELOW = "PRICE_BELOW"    # price <= threshold (quote currency)
    DAY_GAIN = "DAY_GAIN"          # day change % >= threshold
    DAY_LOSS = "DAY_LOSS"          # day change % <= -threshold
    # From the position's average cost at the time of the check (0039):
    # price >= avg_cost * (1 + threshold/100), price <= avg_cost * (1 - threshold/100).
    COST_ABOVE = "COST_ABOVE"
    COST_BELOW = "COST_BELOW"


# Rule families, shared by the evaluator, the router and the schemas.
DAY_RULES = (AlertRule.DAY_GAIN, AlertRule.DAY_LOSS)
COST_RULES = (AlertRule.COST_ABOVE, AlertRule.COST_BELOW)


class Alert(Base):
    """Price/move alert: armed until the rule first matches, then stamped with
    the trigger time/price and silent until re-armed. A day-move alert with
    ``repeat`` on re-arms itself: it may fire again once per session."""
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    rule: Mapped[AlertRule] = mapped_column(Enum(AlertRule))
    # Price level for PRICE_* rules; percent magnitude (positive) for DAY_*
    # and COST_* rules.
    threshold: Mapped[float] = mapped_column(Float)
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    triggered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    triggered_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 0039. repeat (DAY_GAIN / DAY_LOSS only): after firing the alert becomes
    # eligible again at the next session. session_only: judged on regular-
    # session data only (no pre-market / after-hours prints). Both off for
    # every alert that existed before, and for the app-managed ones (bell,
    # advisor anchor). triggered_session: the session (the quote's
    # session_date) the alert last fired in; NULL when unknown, then the
    # local day of triggered_at stands in.
    repeat: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    session_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    triggered_session: Mapped[date | None] = mapped_column(Date, nullable=True)
    # When the user saw the trigger in the UI; unseen triggers drive the badge.
    seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # The Discord push of the trigger (0038): when a POST succeeded, and how
    # many POSTs were tried, the first included. 0 = never tried (Discord was
    # off or had no webhook when it fired): such an alert is never sent
    # later. Cleared with the trigger when the alert is re-armed.
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    push_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Watchlist item this alert is the armed "notify at target" bell for.
    # App-managed link (no FK, like every cross-table ref here); arming,
    # re-tuning and deletion are owned by the watchlist router.
    watchlist_item_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True
    )
    # Advisor call whose anchor level this alert watches (0027): one armed
    # alert per open, level-anchored call inside its follow window, created,
    # retuned and retired by advice.sync_level_alerts — never by hand. Same
    # app-managed-link convention as the watchlist bell.
    advice_call_id: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True
    )


class NewsArticle(Base):
    """Locally stored news article for a ticker, fetched on demand from the
    free news feeds (news_sources). Sentiment columns are filled in phase 2
    (LLM analysis) and stay NULL until then."""
    __tablename__ = "news_articles"
    __table_args__ = (UniqueConstraint("ticker", "url", name="uq_news_ticker_url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(100), default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    content: Mapped[str] = mapped_column(Text, default="")

    EXCERPT_CHARS = 300

    @property
    def excerpt(self) -> str:
        """The opening of the scraped text, whitespace collapsed — all a list
        of articles shows of it (the API never ships `content` whole: up to
        20k characters per article, 7.8 MB for one ticker's list)."""
        clean = " ".join((self.content or "").split())
        if len(clean) <= self.EXCERPT_CHARS:
            return clean
        return clean[: self.EXCERPT_CHARS].rstrip() + "…"

    # Small LLM-written brief of the article body. Filled by the maintenance
    # loop for earnings-call transcripts (the Calendar tab's tap-open card);
    # NULL until summarized — and stays NULL for ordinary articles today.
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    sentiment: Mapped[str | None] = mapped_column(String(10), nullable=True)
    sentiment_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    sentiment_rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    sentiment_model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    analyzed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NewsFetchFailure(Base):
    """Negative cache for article fetches: a URL the provider could not read
    (paywall, bot wall, dead link), keyed by URL alone because the same page
    fails the same way whichever ticker's search surfaced it. Nothing was
    stored on failure before, so every sweep re-fetched the same ~10% of
    hostile URLs; news.aggregate skips a URL that failed within the TTL and
    news.prune drops rows once they are old enough to be worth a retry."""
    __tablename__ = "news_fetch_failures"

    url: Mapped[str] = mapped_column(Text, primary_key=True)
    failed_at: Mapped[datetime] = mapped_column(DateTime)
    error: Mapped[str] = mapped_column(Text, default="")


class NewsBrief(Base):
    """Deep-dive narrative written by the cloud LLM across ALL stored news
    for a ticker (the "advisor brief"). History is kept so briefs can be
    compared over time; rows are immutable once written."""
    __tablename__ = "news_briefs"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    model: Mapped[str] = mapped_column(String(100))
    article_count: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)


class SentimentSnapshot(Base):
    """Daily record of a ticker's news-sentiment rollup, upserted whenever
    sentiment analysis runs. Consecutive distinct dates give flip detection
    ("bullish yesterday, bearish today") without recomputing history."""
    __tablename__ = "sentiment_snapshots"
    __table_args__ = (
        UniqueConstraint("ticker", "date", name="uq_sentiment_ticker_date"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20), index=True)
    date: Mapped[date] = mapped_column(Date)
    label: Mapped[str] = mapped_column(String(10))
    avg_score: Mapped[float] = mapped_column(Float)
    analyzed: Mapped[int] = mapped_column(Integer)


class Candidate(Base):
    """Discovery-pipeline output: a ticker the machine sourced from web
    research as a potential opportunity, with the evidence that surfaced it.
    Status tracks the funnel (new -> promoted to watchlist | dismissed);
    a ticker enters the pool at most once, so dismissals are sticky and
    re-runs can never re-pitch a name."""
    __tablename__ = "candidates"
    __table_args__ = (UniqueConstraint("ticker", name="uq_candidate_ticker"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ticker: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(12))  # "gap" | "consequence"
    # The gap it fills or the market-excitement chain it rides (planner's
    # rationale), and the extractor's one-sentence why for this company.
    theme: Mapped[str] = mapped_column(Text, default="")
    thesis: Mapped[str] = mapped_column(Text, default="")
    evidence_url: Mapped[str] = mapped_column(Text, default="")
    evidence_title: Mapped[str] = mapped_column(Text, default="")
    # The deep-research pass's written case (markdown: chain, gap, numbers,
    # bear case, what to check first) — the reasoning the old funnel used to
    # discard with the thinking trace. NULL on candidates found before the
    # 2026-07-28 rework and on the rare finalist whose research call failed.
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Market-data sector, for grouping the pool in the UI; "" until the
    # discovery GET backfills it (the lookup is lazy, off the scan's hot path).
    sector: Mapped[str] = mapped_column(Text, default="")
    # Quote at discovery time (validation proof); display refreshes live.
    last_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="")
    # Hard facts captured once at scan time from market data (all nullable —
    # thin listings simply lack them). market_cap is in the quote currency.
    market_cap: Mapped[float | None] = mapped_column(Float, nullable=True)
    pe_ratio: Mapped[float | None] = mapped_column(Float, nullable=True)
    dividend_yield_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    week52_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    week52_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="new", index=True)
    # Why it was dismissed (optional, one of discovery.DISMISS_REASONS) —
    # the taste signal future scan planning learns from.
    dismiss_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DailyBrief(Base):
    """One LLM-written morning digest per calendar day: the broad market
    tape plus the investor's owned sectors, in prose — never a ticker-by-
    ticker list. Regenerating on the same day replaces that day's row;
    prior days are kept as browsable history (tiny rows). Written only on
    explicit action (the One Button's brief step or the Dashboard card) —
    never by background maintenance."""
    __tablename__ = "daily_briefs"
    __table_args__ = (UniqueConstraint("date", name="uq_daily_brief_date"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    model: Mapped[str] = mapped_column(String(100))
    content: Mapped[str] = mapped_column(Text)


class AdvisorReport(Base):
    """Portfolio-level LLM analysis (CIO review with pre-mortem, …). Stores the
    digest the model saw alongside its report, so history is a time series
    of portfolio state + judgment; rows are immutable once written."""
    __tablename__ = "advisor_reports"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    model: Mapped[str] = mapped_column(String(100))
    digest: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    # When the scorecard extraction ran for this report (None = not yet —
    # the backfill picks it up). Stamped even when zero calls were found,
    # so "extracted, nothing actionable" is distinguishable from "pending".
    calls_extracted_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )


class AdvisorQuestion(Base):
    """One conversational exchange with the advisor (POST /api/advisor/ask):
    a free-form question answered in the advisor's own voice over the same
    digest machinery the lenses use. Unlike reports, the context digest is
    NOT stored — Q&A is chatty (many rows, ~100k chars of context each) and
    the exchange itself is the value; recent rows are embedded back into the
    next question's context so follow-ups work. Never scorecard-extracted:
    standing calls come from reports only."""
    __tablename__ = "advisor_questions"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    model: Mapped[str] = mapped_column(String(100))
    question: Mapped[str] = mapped_column(Text)
    answer: Mapped[str] = mapped_column(Text)


class AdviceCall(Base):
    """One STANDING call the adviser holds (2026-07-29 revival): a bottom-line
    commitment (buy/trim/exit only), folded across reports — a re-affirmation
    updates the same row (last_affirmed_at, times_affirmed, latest wording)
    and an opposite-side call stamps reversed_at. Columns are extraction-time
    facts only — whether the call was followed (trade log) and how it aged
    (price store) are recomputed on every read, so the scorecard is never
    stale and deletion of a report takes its calls along."""
    __tablename__ = "advice_calls"

    id: Mapped[int] = mapped_column(primary_key=True)
    report_id: Mapped[int] = mapped_column(index=True)  # the report that FIRST made the call
    kind: Mapped[str] = mapped_column(String(20), index=True)  # report's lens (relabeled by 0014)
    created_at: Mapped[datetime] = mapped_column(DateTime)  # = first report's date
    ticker: Mapped[str] = mapped_column(String(20))
    # Company name — the misread guard ("KDP — buy" once read as MRK, a held
    # name under an exit call). Filled at extraction time from the report's
    # own wording, the discovery pool, or an info lookup; NULL when none
    # resolved. Pre-0019 rows stay NULL until a fold re-affirms them — the
    # chosen design is organic fill, not a backfill.
    name: Mapped[str | None] = mapped_column(Text, nullable=True)
    action: Mapped[str] = mapped_column(String(10))  # buy|trim|exit (latest wording)
    size_hint: Mapped[str] = mapped_column(Text, default="")
    rationale: Mapped[str] = mapped_column(Text, default="")
    last_affirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    times_affirmed: Mapped[int] = mapped_column(default=1, server_default="1")
    reversed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # The adviser explicitly stood the call down with a bottom-line hold on
    # the same ticker (0021). Like reversed_at: a stored extraction-time
    # fact; the call is judged only up to this day. Sell-side calls never
    # lapse by silence, so this is their only walk-away path.
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # The event date the call's own wording ties it to ("before the Aug 11
    # print"), when one is explicitly stated — shortens the judging window,
    # never extends it. A fold adopts a newly stated horizon; a fold whose
    # extraction carries none keeps the standing anchor (noisy extractions
    # must not erase event dates).
    horizon_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Reference price when the call was made (live quote at generation time,
    # stored close for backfilled history; None when neither resolved).
    price_at_call: Mapped[float | None] = mapped_column(Float, nullable=True)
    # The single TA anchor the call's own bottom line stated ("buy toward
    # sup 78.40"), stored ONLY when stated and it matches a computed S/R
    # level (provenance check at extraction — an invented number drops the
    # level, never the call). Judged on read: a closed follow window that
    # never traded at the level resolves "never offered" instead of ignored.
    level: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency: Mapped[str] = mapped_column(String(10), default="")
    # The investor's own answer (0028, decision D3 of the 2026-09-06
    # review): declined, with the reason in their words. A stored fact like
    # the retirement stamps — the call leaves the Today table, is scored in
    # its own bucket (the cost or benefit of the decision keeps accruing to
    # the window's end, like an ignored call) and stays out of the lenses'
    # re-pitch until the tracker records new evidence since this date. A
    # trade on the call's side inside the window still outranks it: acting
    # is acting. Cleared by "reconsider".
    declined_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    declined_reason: Mapped[str] = mapped_column(Text, default="", server_default="")
    # A DISPUTE (0029, WP5b): the investor disagrees with the standing call
    # and wants an answer, not a closure (Declined is the closure). A flag
    # on the row, never a status — the call keeps folding and scoring as
    # before. The digest marks the call INVESTOR DISPUTES while unanswered,
    # the next Moves report answers under '## Investor disputes', and the
    # extractor stores that paragraph here with the report that gave it. A
    # new dispute clears the previous answer (a re-dispute re-opens the
    # question); a withdrawal clears the flag but keeps a landed answer.
    disputed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    dispute: Mapped[str] = mapped_column(Text, default="", server_default="")
    dispute_answer: Mapped[str] = mapped_column(Text, default="", server_default="")
    dispute_answered_report_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    dispute_answered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class InvestorNote(Base):
    """Advise the adviser (0029, WP5b): dated, topical input from the
    investor — "hold through the print, the 10-Q is the tell" — distinct
    from the standing mandate (the investor_policy setting) and from the
    removed Ask lane (conversational, never in the digest). Open notes ride
    an INVESTOR NOTES digest section; a note is acknowledged by the FIRST
    report whose digest carried it (stamped at generation time — whether a
    matching call appeared is read from the record, never stored), and
    `acknowledged_by` lists every lens that has carried it as
    "kind:report_id" pairs so each lens sees a note once. A STANDING note
    binds like the policy and rides every digest until archived."""
    __tablename__ = "investor_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=lambda: datetime.now(timezone.utc)
    )
    ticker: Mapped[str | None] = mapped_column(String(20), nullable=True, index=True)
    # A note on one of the investor's themes (0034, 2026-11-02) instead of
    # one name: the digest lists the theme's members beside it. Never set
    # together with ticker; both null = the portfolio. No foreign key — a
    # deleted theme leaves the note reading "a theme since deleted".
    theme_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    text: Mapped[str] = mapped_column(Text)
    standing: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    acknowledged_report_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    acknowledged_by: Mapped[str] = mapped_column(Text, default="", server_default="")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


CASH_KINDS = ("deposit", "withdrawal", "interest", "reward", "exchange")
# The kinds that mean money put in or taken out. Everything that asks "how much
# did I deposit" (net deposited, the plan's pace, the digest) counts these and
# nothing else; cash balances count every kind.
OUTSIDE_MONEY_KINDS = frozenset({"deposit", "withdrawal"})


def _default_cash_kind(context) -> str:
    amount = context.get_current_parameters().get("amount") or 0
    return "withdrawal" if amount < 0 else "deposit"


def is_outside_money(flow) -> bool:
    """True for a deposit or a withdrawal. A flow with no kind (a test stub)
    counts as one, as every flow did before 0036."""
    kind = getattr(flow, "kind", None)
    return kind is None or kind in OUTSIDE_MONEY_KINDS


class CashFlow(Base):
    """Cash movements in their native currency: deposits (+) and withdrawals
    (-), interest and rewards (income), and exchanges (two rows sharing a
    pair_id). Used for goal tracking, savings-rate stats and cash balances —
    not for cost basis."""
    __tablename__ = "cash_flows"

    id: Mapped[int] = mapped_column(primary_key=True)
    date: Mapped[date] = mapped_column(Date, index=True)
    amount: Mapped[float] = mapped_column(Float)  # signed
    currency: Mapped[str] = mapped_column(String(3), default="USD")
    notes: Mapped[str] = mapped_column(Text, default="")
    # What the row is (0036): see CASH_KINDS. A row built without a kind takes
    # it from the amount's sign.
    kind: Mapped[str] = mapped_column(
        String(16), default=_default_cash_kind, server_default="deposit"
    )
    pair_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
