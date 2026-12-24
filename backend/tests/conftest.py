import tempfile

import pandas as pd
import pytest
import yfinance
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, SessionLocal
from app.services import claude_cli, market_data, technicals


# yfinance keeps its cookie and the tickers' time zones in the user's own cache
# folder. A test that reaches it must not write there: a run with a shifted clock
# once left a cookie from the future, and every quote on that machine failed.
yfinance.set_tz_cache_location(tempfile.mkdtemp(prefix="portfolio-tests-yf-"))


@pytest.fixture(autouse=True)
def _no_real_claude(monkeypatch):
    """Never start the real Claude Code CLI from a test — it is installed on
    the dev laptop and would spend the owner's plan. The app sees a binary
    that does not exist: `available()` is true (the AI features count as
    ready), but any call that slips past a test's stub fails at once
    (OSError -> ProviderError) and /usage reads come back unreadable. Tests
    that need "not installed" patch `claude_cli.binary` to None themselves —
    the later patch wins on the shared function-scoped monkeypatch. The meter
    and status caches start empty."""
    monkeypatch.setattr(claude_cli, "binary", lambda: "/nonexistent/claude-for-tests")
    claude_cli._usage_cache = None
    claude_cli._status_cache = None
    yield
    claude_cli._usage_cache = None
    claude_cli._status_cache = None


@pytest.fixture(autouse=True)
def _any_host(monkeypatch):
    """The trusted-host check reads $PORTFOLIO_ALLOWED_HOSTS on each request:
    a value exported in the shell that runs the suite (run.sh sets one for
    its backend) would refuse TestClient's "testserver". Tests of the check
    set their own list."""
    monkeypatch.setenv("PORTFOLIO_ALLOWED_HOSTS", "")


@pytest.fixture(autouse=True)
def _isolated_app_db(tmp_path):
    """Point the app's shared SessionLocal at a throwaway database with the
    full schema. Code that opens its own session (price_store, orchestrator,
    news_sweep, maintenance, advice_backfill, and the routers via get_db)
    otherwise reaches backend/data/portfolio.db: on a fresh checkout (CI) that
    file has no tables, and on a dev seat it holds real data that a test run
    must never read or write. configure() rebinds the one sessionmaker those
    modules imported by name. fx's in-memory copy of the stored ticker
    currencies, notify's push bookkeeping and the Advisor page's shared
    scored record belong to that database, so they start empty too."""
    from app import models  # noqa: F401  (register tables)
    from app.services import advice, fx, notify

    def forget() -> None:
        fx.forget_stored()
        advice.forget_shared_scorecard()
        with notify._flight_lock:
            notify._in_flight.clear()
            notify._unstamped.clear()

    engine = create_engine(
        f"sqlite:///{tmp_path / 'app.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    real_bind = SessionLocal.kw.get("bind")
    SessionLocal.configure(bind=engine)
    forget()
    yield
    forget()
    SessionLocal.configure(bind=real_bind)
    engine.dispose()


@pytest.fixture
def db_session():
    """Isolated in-memory database with the full schema. autoflush is off, as
    in app.database.SessionLocal: a query does not see a row the same session
    added and has not flushed, and a test must meet that too (two lines on one
    ticker opened two calls in the app and one here; 2026-12-22 review)."""
    from app import models  # noqa: F401  (register tables)

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine, autoflush=False)()
    yield session
    session.close()


@pytest.fixture
def stub_market(monkeypatch):
    """Patch market_data with controllable in-memory quotes/info/closes."""
    state = {"quotes": {}, "info": {}, "closes": pd.DataFrame()}

    def fake_quotes(tickers):
        return {
            t: state["quotes"].get(t, {"price": None, "prev_close": None})
            for t in tickers
        }

    def fake_info(ticker):
        return state["info"].get(ticker, {})

    def fake_closes(tickers, start):
        cols = [t for t in tickers if t in state["closes"].columns]
        return state["closes"][cols].copy() if cols else pd.DataFrame()

    monkeypatch.setattr(market_data, "get_quotes", fake_quotes)
    monkeypatch.setattr(market_data, "get_info", fake_info)
    monkeypatch.setattr(market_data, "get_close_series", fake_closes)
    return state


@pytest.fixture
def stub_signals(monkeypatch):
    """quick_signals pulls yearly history — keep it canned and offline."""
    monkeypatch.setattr(
        technicals,
        "quick_signals",
        lambda ticker: {"rsi14": 55.0, "trend": "up", "vs_sma200_pct": 10.0},
    )
