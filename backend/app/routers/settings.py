import math
import re

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import CashFlow, Setting, Transaction
from app.services import llm_catalog, notify
from app.services.fx import SUPPORTED_BASES

router = APIRouter(prefix="/api/settings", tags=["settings"])

DEFAULTS = {
    "base_currency": "USD",
    "benchmark": "SPY",
    # News web search (free feeds + article fetch) and the AI features
    # (every Claude call) — each has its own switch on the Settings page.
    "news_web_enabled": "0",
    "llm_enabled": "0",
    "alphavantage_api_key": "",
    "discord_alerts_enabled": "0",
    "discord_webhook_url": "",
    # One Discord push the day before a holding reports (off by default).
    "earnings_reminder_enabled": "0",
    "core_holdings": "",
    "investor_policy": "",
    # The broker's free-trade allowance (2026-09-06 review, U6): trades per
    # period and the day of the month it renews on. Empty budget = no
    # counter anywhere (Today panel, orders panel, digest).
    "trade_slots_per_month": "",
    "trade_slots_reset_day": "",
    # The soft minimum per trade in the base currency (WP6 conduct checks):
    # a buy under it is a "small add" the investor asked to be told about.
    "conduct_min_trade_amount": "",
    # The AI runs on the owner's Claude plan through the Claude Code CLI; the
    # model picks live under <scope>_model / <scope>_think (llm_catalog).
    # The sweep stands down when the plan's 5-hour / weekly meter reaches
    # these percentages, leaving room for the owner's own use (0 = no limit).
    "claude_guard_session_pct": "80",
    "claude_guard_week_pct": "85",
    # Pause the sweep when those meters can't be read (a CLI update changed
    # the /usage wording): off by default, so an unreadable meter leaves the
    # sweep unguarded and the Settings card says so.
    "claude_guard_pause_unreadable": "0",
    # The Tax page (stage 12, E2): the currency its amounts convert into
    # (empty = the base currency, following it when it changes) and the
    # cost method, "average" (average cost, as Holdings) or "fifo".
    "tax_currency": "",
    "tax_method": "average",
    # The welcome page was closed ("Open the dashboard"): it does not open by
    # itself again, also with nothing recorded yet.
    "welcome_done": "0",
}

TAX_METHODS = ("average", "fifo")


def get_setting(db: Session, key: str) -> str:
    row = db.get(Setting, key)
    return row.value if row else DEFAULTS.get(key, "")


def truthy(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on"}


def nothing_recorded(db: Session) -> bool:
    """No trade and no cash flow yet: a new book."""
    return db.query(Transaction.id).first() is None and db.query(CashFlow.id).first() is None


def _set_setting(db: Session, key: str, value: str) -> None:
    """Upsert a setting; an empty value clears the row back to its default."""
    row = db.get(Setting, key)
    if value == "":
        if row:
            db.delete(row)
    elif row:
        row.value = value
    else:
        db.add(Setting(key=key, value=value))


class SettingsOut(BaseModel):
    base_currency: str
    supported_currencies: list[str] = list(SUPPORTED_BASES)
    # Benchmark ticker the performance/risk endpoints compare against.
    benchmark: str = DEFAULTS["benchmark"]
    # News web search (free feeds, no key) and the AI features (Claude Code
    # on the owner's plan) — one switch each.
    news_web_enabled: bool = False
    llm_enabled: bool = False
    # Alpha Vantage (free tier, 25 req/day): powers the daily
    # earnings-calendar cache. Key is a secret — never returned.
    alphavantage_configured: bool = False
    # Model + reasoning level per feature (News, the Advisor, Ask the
    # advisor). The values returned here are effective: the stored pick, or
    # the scope's default.
    news_model: str = ""
    news_think: str = ""
    advisor_model: str = ""
    advisor_think: str = ""
    ask_model: str = ""
    ask_think: str = ""
    # The Claude models, each mapped to the reasoning levels it offers — the
    # Settings dropdowns render from this.
    supported_models: dict[str, list[str]] = {}
    claude_guard_session_pct: int = 80
    claude_guard_week_pct: int = 85
    # Pause the news sweep when the plan meters can't be read.
    claude_guard_pause_unreadable: bool = False
    # Discord alert push: like the API key, the webhook URL is a secret —
    # "configured" says one is stored, the URL itself is never returned.
    discord_alerts_enabled: bool = False
    discord_configured: bool = False
    # The day-before earnings reminder (sent through the same webhook).
    earnings_reminder_enabled: bool = False
    # Comma-separated tickers of deliberate long-term positions managed
    # outside the advisor's scope — flagged CORE HOLD in every digest, and
    # the lenses are instructed not to make trade calls on them.
    core_holdings: str = ""
    # Free-text mandate (risk tolerance, max position weight, cash floor,
    # themes to avoid…) rendered as the INVESTOR POLICY digest section; the
    # shared rules make every lens size within it and flag breaches. Empty =
    # no section, and the adviser reasons without a stated mandate.
    investor_policy: str = ""
    # (The single risk cluster that lived here — risk_cluster_name /
    # _tickers / _cap_pct — became the themes of /api/themes in 0033.)
    # Free trades per allowance period and the day of the month the
    # allowance renews (1-28), both as strings; an empty budget turns the
    # trade-slot counter off.
    trade_slots_per_month: str = ""
    trade_slots_reset_day: str = ""
    conduct_min_trade_amount: str = ""
    # The Tax page's defaults (its own pickers override them per visit): the
    # effective tax currency (the base currency until one is saved, then
    # tax_currency_follows_base is false) and the method.
    tax_currency: str = ""
    tax_currency_follows_base: bool = True
    tax_method: str = "average"
    # The app opens on the welcome page: nothing is recorded yet and the page
    # was not closed. An older book that never saw it is not sent there.
    welcome: bool = False


class SettingsUpdate(BaseModel):
    """Partial update: omitted fields are unchanged. An empty string clears an
    API key; an empty model/level resets that feature's choice to its
    default."""
    base_currency: str | None = None
    benchmark: str | None = Field(default=None, max_length=15)
    news_web_enabled: bool | None = None
    llm_enabled: bool | None = None
    alphavantage_api_key: str | None = Field(default=None, max_length=200)
    news_model: str | None = Field(default=None, max_length=200)
    news_think: str | None = Field(default=None, max_length=20)
    advisor_model: str | None = Field(default=None, max_length=200)
    advisor_think: str | None = Field(default=None, max_length=20)
    ask_model: str | None = Field(default=None, max_length=200)
    ask_think: str | None = Field(default=None, max_length=20)
    claude_guard_session_pct: int | None = Field(default=None, ge=0, le=100)
    claude_guard_week_pct: int | None = Field(default=None, ge=0, le=100)
    claude_guard_pause_unreadable: bool | None = None
    discord_alerts_enabled: bool | None = None
    discord_webhook_url: str | None = Field(default=None, max_length=200)
    earnings_reminder_enabled: bool | None = None
    core_holdings: str | None = Field(default=None, max_length=200)
    investor_policy: str | None = Field(default=None, max_length=2000)
    trade_slots_per_month: str | None = Field(default=None, max_length=4)
    trade_slots_reset_day: str | None = Field(default=None, max_length=2)
    conduct_min_trade_amount: str | None = Field(default=None, max_length=12)
    # One of the supported currencies; empty = follow the base currency.
    tax_currency: str | None = Field(default=None, max_length=3)
    # "average" or "fifo"; empty = the default (average).
    tax_method: str | None = Field(default=None, max_length=10)
    welcome_done: bool | None = None


def _apply_model(db: Session, scope: str, value: str | None) -> None:
    """Validate a feature's model against the Claude models, then store it."""
    if value is None:
        return
    model = value.strip()
    models = llm_catalog.available_models()
    if model and model not in models:
        raise HTTPException(422, f"{scope}_model must be one of the Claude models: {models}")
    _set_setting(db, llm_catalog.setting_key(scope, "model"), model)


def _apply_think(db: Session, scope: str, value: str | None) -> None:
    """Validate a feature's reasoning level, then store it."""
    if value is None:
        return
    think = value.strip()
    levels = llm_catalog.think_levels()
    if think and think not in levels:
        raise HTTPException(422, f"{scope}_think must be one of {levels}")
    _set_setting(db, llm_catalog.setting_key(scope, "think"), think)


def _pct(db: Session, key: str) -> int:
    try:
        return int(get_setting(db, key))
    except ValueError:
        return int(DEFAULTS[key])


def _settings_out(db: Session) -> SettingsOut:
    levels = llm_catalog.think_levels()
    return SettingsOut(
        base_currency=get_setting(db, "base_currency"),
        benchmark=get_setting(db, "benchmark"),
        news_web_enabled=truthy(get_setting(db, "news_web_enabled")),
        llm_enabled=truthy(get_setting(db, "llm_enabled")),
        alphavantage_configured=bool(get_setting(db, "alphavantage_api_key").strip()),
        news_model=llm_catalog.resolve_model(db, "news"),
        news_think=llm_catalog.resolve_think(db, "news"),
        advisor_model=llm_catalog.resolve_model(db, "advisor"),
        advisor_think=llm_catalog.resolve_think(db, "advisor"),
        ask_model=llm_catalog.resolve_model(db, "ask"),
        ask_think=llm_catalog.resolve_think(db, "ask"),
        supported_models={m: levels for m in llm_catalog.available_models()},
        claude_guard_session_pct=_pct(db, "claude_guard_session_pct"),
        claude_guard_week_pct=_pct(db, "claude_guard_week_pct"),
        claude_guard_pause_unreadable=truthy(get_setting(db, "claude_guard_pause_unreadable")),
        discord_alerts_enabled=truthy(get_setting(db, "discord_alerts_enabled")),
        discord_configured=bool(get_setting(db, "discord_webhook_url").strip()),
        earnings_reminder_enabled=truthy(get_setting(db, "earnings_reminder_enabled")),
        core_holdings=get_setting(db, "core_holdings"),
        investor_policy=get_setting(db, "investor_policy"),
        trade_slots_per_month=get_setting(db, "trade_slots_per_month"),
        trade_slots_reset_day=get_setting(db, "trade_slots_reset_day"),
        conduct_min_trade_amount=get_setting(db, "conduct_min_trade_amount"),
        tax_currency=(
            get_setting(db, "tax_currency").strip().upper()
            or get_setting(db, "base_currency")
        ),
        tax_currency_follows_base=not get_setting(db, "tax_currency").strip(),
        tax_method=(
            get_setting(db, "tax_method").strip().lower()
            if get_setting(db, "tax_method").strip().lower() in TAX_METHODS
            else DEFAULTS["tax_method"]
        ),
        welcome=not truthy(get_setting(db, "welcome_done")) and nothing_recorded(db),
    )


@router.get("", response_model=SettingsOut)
def read_settings(db: Session = Depends(get_db)):
    return _settings_out(db)


class ImpactItem(BaseModel):
    key: str
    label: str
    value: float


class BaseCurrencyImpact(BaseModel):
    base_currency: str
    items: list[ImpactItem]


@router.get("/base-currency-impact", response_model=BaseCurrencyImpact)
def base_currency_impact(db: Session = Depends(get_db)):
    """What switching the base currency would not convert (A8): the goal's
    target, the monthly plan and the conduct minimum are plain numbers that
    would be read in the new currency as they stand. The sidebar asks before
    it switches and names these."""
    from app.services import goal as goal_service

    base = get_setting(db, "base_currency")
    return BaseCurrencyImpact(
        base_currency=base,
        items=[ImpactItem(**i) for i in goal_service.base_currency_impact(db, base)],
    )


@router.put("", response_model=SettingsOut)
def update_settings(payload: SettingsUpdate, db: Session = Depends(get_db)):
    if payload.base_currency is not None:
        ccy = payload.base_currency.strip().upper()
        if ccy not in SUPPORTED_BASES:
            raise HTTPException(422, f"base_currency must be one of {SUPPORTED_BASES}")
        if ccy != get_setting(db, "base_currency"):
            # A goal set before it remembered its currency keeps the base it
            # was typed in, so the Goal page can say the base has moved (A8).
            from app.services import goal as goal_service

            goal_service.remember_goal_currency(db, get_setting(db, "base_currency"))
        _set_setting(db, "base_currency", ccy)
    if payload.benchmark is not None:
        # Any Yahoo symbol is accepted (empty resets to the default); the
        # curated dropdown lives in the frontend only.
        bench = payload.benchmark.strip().upper()
        if bench and not re.fullmatch(r"[A-Z0-9.^=-]{1,15}", bench):
            raise HTTPException(422, "benchmark must be a ticker symbol, e.g. SPY or URTH")
        _set_setting(db, "benchmark", bench)
    if payload.news_web_enabled is not None:
        _set_setting(db, "news_web_enabled", "1" if payload.news_web_enabled else "")
    if payload.llm_enabled is not None:
        _set_setting(db, "llm_enabled", "1" if payload.llm_enabled else "")
    if payload.alphavantage_api_key is not None:
        _set_setting(db, "alphavantage_api_key", payload.alphavantage_api_key.strip())
    for key in ("claude_guard_session_pct", "claude_guard_week_pct"):
        value = getattr(payload, key)
        if value is not None:
            _set_setting(db, key, str(value))
    if payload.claude_guard_pause_unreadable is not None:
        _set_setting(
            db, "claude_guard_pause_unreadable", "1" if payload.claude_guard_pause_unreadable else ""
        )
    # Model + reasoning are per feature.
    _apply_model(db, "news", payload.news_model)
    _apply_think(db, "news", payload.news_think)
    _apply_model(db, "advisor", payload.advisor_model)
    _apply_think(db, "advisor", payload.advisor_think)
    _apply_model(db, "ask", payload.ask_model)
    _apply_think(db, "ask", payload.ask_think)
    if payload.discord_alerts_enabled is not None:
        _set_setting(
            db, "discord_alerts_enabled", "1" if payload.discord_alerts_enabled else ""
        )
    if payload.earnings_reminder_enabled is not None:
        _set_setting(
            db, "earnings_reminder_enabled", "1" if payload.earnings_reminder_enabled else ""
        )
    if payload.discord_webhook_url is not None:
        url = payload.discord_webhook_url.strip()
        if url and not url.startswith(notify.WEBHOOK_PREFIXES):
            raise HTTPException(
                422,
                "discord_webhook_url must be a Discord webhook URL "
                "(https://discord.com/api/webhooks/…)",
            )
        _set_setting(db, "discord_webhook_url", url)
    if payload.core_holdings is not None:
        # Normalize to "T1, T2"; each entry must look like a ticker (empty
        # clears the list). Same symbol alphabet the benchmark accepts.
        tickers = [t.strip().upper() for t in payload.core_holdings.split(",") if t.strip()]
        for t in tickers:
            if not re.fullmatch(r"[A-Z0-9.^=-]{1,15}", t):
                raise HTTPException(
                    422,
                    f"core_holdings must be comma-separated ticker symbols — {t!r} isn't one",
                )
        _set_setting(db, "core_holdings", ", ".join(tickers))
    if payload.investor_policy is not None:
        # Free text — stored as written (whitespace-trimmed); empty clears it.
        _set_setting(db, "investor_policy", payload.investor_policy.strip())
    if payload.trade_slots_per_month is not None:
        raw = payload.trade_slots_per_month.strip()
        if raw:
            if not raw.isdigit() or not 0 < int(raw) <= 999:
                raise HTTPException(
                    422, "trade_slots_per_month must be a whole number of trades (1-999)"
                )
            raw = str(int(raw))
        _set_setting(db, "trade_slots_per_month", raw)
    if payload.trade_slots_reset_day is not None:
        raw = payload.trade_slots_reset_day.strip()
        if raw:
            if not raw.isdigit() or not 1 <= int(raw) <= 28:
                raise HTTPException(
                    422, "trade_slots_reset_day must be a day of the month from 1 to 28"
                )
            raw = str(int(raw))
        _set_setting(db, "trade_slots_reset_day", raw)
    if payload.conduct_min_trade_amount is not None:
        raw = payload.conduct_min_trade_amount.strip().replace(",", "")
        if raw:
            try:
                value = float(raw)
            except ValueError:
                value = -1.0
            if not math.isfinite(value) or value < 0:
                raise HTTPException(
                    422, "conduct_min_trade_amount must be an amount in the base currency (0 clears it)"
                )
            raw = f"{value:.15g}" if value > 0 else ""
        _set_setting(db, "conduct_min_trade_amount", raw)
    if payload.tax_currency is not None:
        ccy = payload.tax_currency.strip().upper()
        if ccy and ccy not in SUPPORTED_BASES:
            raise HTTPException(
                422, f"tax_currency must be one of {SUPPORTED_BASES} (empty follows the base currency)"
            )
        _set_setting(db, "tax_currency", ccy)
    if payload.tax_method is not None:
        method = payload.tax_method.strip().lower()
        if method and method not in TAX_METHODS:
            raise HTTPException(422, f"tax_method must be one of {TAX_METHODS}")
        # The default is stored as no row, like every other cleared setting.
        _set_setting(db, "tax_method", "" if method == DEFAULTS["tax_method"] else method)
    if payload.welcome_done is not None:
        _set_setting(db, "welcome_done", "1" if payload.welcome_done else "")
    db.commit()
    return _settings_out(db)


@router.get("/claude-status")
def claude_status(refresh: bool = False) -> dict:
    """The Claude Code CLI on this machine: installed, version, signed in,
    plan, the plan's 5-hour and weekly meters and whether they could be read
    (``plan_meters``: readable / unreadable / not_applicable), and today's
    calls with their API-equivalent cost. Separate from GET /api/settings because each piece
    starts the CLI (a few seconds, cached briefly); ``refresh`` re-reads the
    meters."""
    from app.services import claude_cli

    if refresh:
        claude_cli.read_usage(max_age=0)
    return claude_cli.status()


@router.post("/discord/test")
def discord_test(db: Session = Depends(get_db)) -> dict[str, str]:
    """Send a test message to the configured Discord webhook."""
    url = get_setting(db, "discord_webhook_url").strip()
    if not url:
        raise HTTPException(400, "No Discord webhook configured")
    try:
        notify.send(url, "Cometfolio: test message — alerts will arrive here.")
    except Exception as exc:
        raise HTTPException(502, notify.safe_error(exc))
    return {"status": "sent"}
