import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.database import init_db
from app.routers import (
    advisor,
    alerts,
    analysis,
    backup,
    calendar,
    cashflows,
    daily_brief,
    discovery,
    goal,
    income,
    insights,
    news,
    orchestrator,
    orders,
    other_assets,
    portfolio,
    search,
    settings,
    tax,
    themes,
    watchlist,
)
from app.version import __version__

# When this process started: the System card's "Up since".
STARTED_AT = datetime.now(timezone.utc)
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
# One line, "<version or short commit> <ISO date>", written by
# packaging/build-release.sh or deploy/deploy-to-pi.sh.
# Missing on a dev checkout, where the version reads "dev".
VERSION_FILE = Path(__file__).resolve().parent.parent / "VERSION"


def _app_version() -> str:
    try:
        lines = VERSION_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return "dev"
    first = lines[0].strip() if lines else ""
    return first or "dev"


def _safe_static_file(full_path: str) -> Path | None:
    """Resolve a request path to a real file *inside* STATIC_DIR, or None to
    fall back to index.html.

    The containment check is security-critical: without it an encoded ``..``
    traversal (e.g. ``/..%2fdata%2fportfolio.db``) escapes the static root and
    serves the financial DB — and with it the stored API key and webhook — or
    any other process-readable file. ``resolve()`` collapses the ``..`` segments
    so the ``is_relative_to`` gate can reject anything that climbs out.
    """
    if not full_path:
        return None
    root = STATIC_DIR.resolve()
    candidate = (root / full_path).resolve()
    if candidate.is_relative_to(root) and candidate.is_file():
        return candidate
    return None


def _unknown_api_path(full_path: str) -> JSONResponse | None:
    """A 404 JSON answer for a path under /api that no route took, else None.

    The SPA catch-all would otherwise answer a mistyped API address with the
    web page and a 200, which a script reads as success."""
    if full_path == "api" or full_path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    return None


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    from app.services import backup_download, maintenance

    backup_download.remove_leftovers()  # a download cut short by a crash

    task = asyncio.create_task(maintenance.run_forever())
    yield
    task.cancel()


app = FastAPI(title="Cometfolio API", version=__version__, lifespan=lifespan)

# Middleware order: add_middleware inserts at the OUTSIDE, so the first one
# added here sits closest to the routes. GZip goes first on purpose — it must
# see each route's plain response (one body, exact Content-Length) to honour
# minimum_size; behind a BaseHTTPMiddleware every reply arrives as a stream
# and would be compressed whole, tiny health checks included. The 605 KB
# echarts chunk and the ~300 KB holdings/history JSON shrink 3-5x over the
# tailnet; a JSON reply under 1 KB isn't worth the CPU.
app.add_middleware(GZipMiddleware, minimum_size=1024)

# The Vite dev server proxies /api, but allow direct calls from it too.
DEV_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=DEV_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _cross_site(request: Request) -> bool:
    """Is this a state-changing request a foreign web page is driving?

    The API has no login, and CORS only hides the RESPONSE from a foreign
    origin — the request still runs. A hostile page open in a browser on a
    tailnet device could therefore fire body-less POSTs (start a One Button
    run, promote a candidate, acknowledge alerts) without ever reading the
    answer. Browsers stamp every request with Sec-Fetch-Site and, for
    cross-origin writes, Origin; curl and scripts send neither,
    so they keep working, and the SPA is same-origin (or the Vite dev
    origin CORS already trusts).
    """
    if request.method in SAFE_METHODS:
        return False
    fetch_site = request.headers.get("sec-fetch-site", "").lower()
    origin = request.headers.get("origin")
    if fetch_site:
        # Every current browser sends it; it is the authoritative answer
        # and does not depend on what Host the reverse proxy forwards.
        # "same-site" is another app on this machine or this tailnet (another
        # port, another machine's name): not this one, so refused too, but for
        # the Vite dev server.
        return fetch_site == "cross-site" or (fetch_site == "same-site" and origin not in DEV_ORIGINS)
    if not origin or origin in DEV_ORIGINS:
        return False
    hosts = {
        h.lower()
        for h in (request.headers.get("host", ""), request.headers.get("x-forwarded-host", ""))
        if h
    }
    return urlsplit(origin).netloc.lower() not in hosts


@app.middleware("http")
async def refuse_cross_site_writes(request: Request, call_next):
    if _cross_site(request):
        return JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
    return await call_next(request)


IMMUTABLE = "public, max-age=31536000, immutable"


def _cache_policy(path: str, status: int) -> str:
    """Cache-Control for a response, by what the path serves.

    Without an explicit policy browsers cache heuristically off Last-Modified,
    and a phone kept showing the pre-deploy bundle for hours. Vite fingerprints
    everything under /assets (a changed file gets a new name), so a served
    asset may live in the cache for a year; the shell and the other static
    files keep their names across deploys, so they must revalidate every time
    (no-cache = conditional GET, still a 304 when unchanged); API data is
    live and never worth keeping. A failed asset lookup is not the asset —
    it falls through to revalidation instead of pinning a 404 for a year.
    """
    if path.startswith("/api/"):
        return "no-store"
    if path.startswith("/assets/") and status < 400:
        return IMMUTABLE
    return "no-cache"


# What a page of this app may load: its own files only. Styles may be inline
# (React and the chart tooltips set them); a script may not. The share card
# draws through data: and blob: images.
CONTENT_POLICY = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
# FastAPI's own API pages load their script from a CDN.
API_PAGES = ("/docs", "/redoc")


def _security_headers(path: str) -> dict[str, str]:
    """Nobody may show the app in a frame (a hidden one can steal a click),
    and a page that somehow got a foreign script would not run it."""
    return {
        "content-security-policy": "frame-ancestors 'none'" if path.startswith(API_PAGES) else CONTENT_POLICY,
        "x-frame-options": "DENY",
        "x-content-type-options": "nosniff",
        "referrer-policy": "same-origin",
    }


@app.middleware("http")
async def response_headers(request: Request, call_next):
    response = await call_next(request)
    for name, value in _security_headers(request.url.path).items():
        response.headers.setdefault(name, value)
    # setdefault: a route that states its own policy keeps it.
    response.headers.setdefault(
        "cache-control", _cache_policy(request.url.path, response.status_code)
    )
    return response


# ---------- the size of a request ----------

# The largest thing anyone sends is a broker statement: the import form takes a
# file of 2 MB (about 20,000 rows), which is a little more once it is JSON.
MAX_BODY_BYTES = 3_000_000


class BodyLimitMiddleware:
    """Refuse a request body over MAX_BODY_BYTES before it is read: parsing a
    10 MB statement kept the app busy for ten seconds. Browsers and curl state
    the length; a body sent without one is refused as well."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            length = headers.get("content-length", "0")
            refused = None
            if "transfer-encoding" in headers or not length.isdigit():
                refused = JSONResponse({"detail": "The request must state its length."}, status_code=411)
            elif int(length) > MAX_BODY_BYTES:
                refused = JSONResponse(
                    {"detail": f"Too large: the limit is {MAX_BODY_BYTES // 1_000_000} MB."}, status_code=413
                )
            if refused is not None:
                await refused(scope, receive, send)
                return
        await self.app(scope, receive, send)


app.add_middleware(BodyLimitMiddleware)


# ---------- who may open it from the phone ----------

# Both are written by `cometfolio phone` and removed by `cometfolio phone off`:
# this computer's name in the owner's Tailscale network, and their account.
PHONE_HOST_ENV = "PORTFOLIO_PHONE_HOST"
PHONE_USER_ENV = "PORTFOLIO_PHONE_USER"
FORWARDED_HEADERS = ("x-forwarded-host", "x-forwarded-for", "x-forwarded-proto", "forwarded")


class PhoneOwnerMiddleware:
    """With $PORTFOLIO_PHONE_USER set, a request that came through
    `tailscale serve` is answered for that Tailscale account only. A Tailscale
    network can hold other people's devices, and the app has no login.

    Such a request is known by its X-Forwarded headers: serve sets them
    itself, always. The Host says nothing, because serve passes on what the
    device sent, and any device can call itself "localhost". Serve also drops
    a Tailscale-User-Login the device sent and writes the real one; a tagged
    device or the open internet (Funnel) has none, and is refused. Programs on
    this computer reach the app without any of these headers, as before."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        owner = os.environ.get(PHONE_USER_ENV, "").strip().lower()
        if owner and scope["type"] in ("http", "websocket"):
            headers = Headers(scope=scope)
            login = headers.get("tailscale-user-login", "").strip().lower()
            if login != owner and any(name in headers for name in FORWARDED_HEADERS):
                if scope["type"] == "http":
                    refused = JSONResponse(
                        {"detail": "Only the Tailscale account that owns this app can open it."}, status_code=403
                    )
                    await refused(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


app.add_middleware(PhoneOwnerMiddleware)


# ---------- the trusted-host check (2026-11-14 review B7) ----------

ALLOWED_HOSTS_ENV = "PORTFOLIO_ALLOWED_HOSTS"
# Without the variable the app answers on its own machine only.
LOCAL_HOSTS = "127.0.0.1,localhost,::1"


def _host_name(value: str) -> str:
    """The host part of a Host header or of a list entry: lower case, no
    port, no trailing dot. "Pi.Example:443" -> "pi.example",
    "[::1]:8000" -> "::1"; a bare IPv6 address (a list entry) is kept."""
    v = value.strip().lower()
    if v.startswith("["):
        end = v.find("]")
        v = v[1:end] if end > 0 else ""
    elif v.count(":") == 1:
        v = v.split(":", 1)[0]
    return v.rstrip(".")


@lru_cache(maxsize=4)
def _allowed_hosts(raw: str) -> frozenset[str]:
    return frozenset(h for h in map(_host_name, raw.split(",")) if h)


class AllowedHostsMiddleware:
    """Answer 400 to a request whose Host is not in $PORTFOLIO_ALLOWED_HOSTS
    (comma-separated, port ignored, case-insensitive), before anything else
    runs, /api/health included. Unset means LOCAL_HOSTS; set but empty allows
    every host, which has to be asked for.

    The API has no login, so a page served from any name that resolves to
    127.0.0.1 (DNS rebinding) could otherwise read it from the owner's
    browser as if it were same-origin: a development server with real data
    in it is the exposed case. The variable is read on each
    request (the parse is cached), so the unit file, run.sh and the tests
    set it without the app object knowing. A pure ASGI middleware, not
    Starlette's TrustedHostMiddleware: that one compares case-sensitively
    and cannot read a bracketed IPv6 Host."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket"):
            allowed = _allowed_hosts(os.environ.get(ALLOWED_HOSTS_ENV, LOCAL_HOSTS))
            if allowed:  # an empty list already allows every host
                allowed |= _allowed_hosts(os.environ.get(PHONE_HOST_ENV, ""))
            host = _host_name(Headers(scope=scope).get("host", ""))
            if allowed and host not in allowed:
                if scope["type"] == "http":
                    refused = JSONResponse({"detail": "Invalid host header"}, status_code=400)
                    await refused(scope, receive, send)
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


# Added LAST on purpose: add_middleware wraps everything added before it, so
# this check runs first, ahead of the cross-site guard, the cache headers
# and every route. Keep any later middleware above this line.
app.add_middleware(AllowedHostsMiddleware)

app.include_router(portfolio.router)
app.include_router(income.router)
app.include_router(tax.router)
app.include_router(watchlist.router)
app.include_router(analysis.router)
app.include_router(insights.router)
app.include_router(settings.router)
app.include_router(themes.router)
app.include_router(goal.router)
app.include_router(other_assets.router)
app.include_router(cashflows.router)
app.include_router(alerts.router)
app.include_router(news.router)
app.include_router(advisor.router)
app.include_router(discovery.router)
app.include_router(daily_brief.router)
app.include_router(orchestrator.router)
app.include_router(orders.router)
app.include_router(search.router)
app.include_router(calendar.router)
app.include_router(backup.router)


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/status")
def data_status():
    """Market-data freshness, background-job state and store size."""
    from app.services import alerts as alert_engine
    from app.services import calendar as macro_calendar
    from app.services import llm_gate, maintenance, market_data, notify, price_store

    def iso(ts: float | None) -> str | None:
        if ts is None:
            return None
        return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()

    dividend_check = maintenance.dividend_check_status()

    return {
        "version": _app_version(),
        "quote_ttl_seconds": market_data.QUOTE_TTL,
        "history_ttl_seconds": market_data.HISTORY_TTL,
        "info_ttl_seconds": market_data.INFO_TTL,
        "refresh_interval_seconds": maintenance.REFRESH_INTERVAL_SECONDS,
        "last_quote_fetch": iso(market_data.last_fetch["quotes"]),
        "last_history_fetch": iso(market_data.last_fetch["history"]),
        "last_info_fetch": iso(market_data.last_fetch["info"]),
        "last_background_refresh": iso(maintenance.last_refresh),
        "last_snapshot": maintenance.latest_snapshot_date(),
        "last_backup": maintenance.latest_backup_date(),
        # Size of that nightly backup file (null when there is none yet), and
        # when this process started: the Settings page's System card.
        "last_backup_bytes": maintenance.latest_backup_bytes(),
        # The daily read of each holding's dividends and splits from Yahoo
        # (stage 9): when a history was last read (ISO, UTC; null = never),
        # and the tickers whose last attempt failed.
        "last_dividend_check": dividend_check["last"],
        "dividend_check_failed": dividend_check["failed"],
        "started_at": STARTED_AT.isoformat(),
        # Last date of the Calendar tab's static macro table (ISO): the page
        # warns when it runs short, so the yearly update is not forgotten.
        "macro_calendar_ends": macro_calendar.macro_calendar_ends(),
        "last_alert_check": iso(alert_engine.last_check),
        "last_alert_push": iso(notify.last_push),
        "alert_push_error": notify.last_error,
        # Label of the LLM task holding the app-wide gate, or null when idle.
        # The Ask panel uses this to explain WHY asking is locked (a long ask
        # or pipeline survives page navigation server-side) and to unlock
        # itself the moment the holder finishes.
        "llm_busy": llm_gate.current(),
        "price_store_rows": price_store.row_count(),
        # Histories this process rewrote after a vendor adjustment/stale
        # answer: [ticker, date, reason], newest last.
        "price_store_rewrites": [list(r) for r in price_store.recent_rewrites],
        # Sessions Yahoo served late that the daily check filled in place:
        # [ticker, date of the fill, [sessions]], newest last.
        "price_store_fills": [list(r) for r in price_store.recent_fills],
        # Completed sessions Yahoo's daily bars lack RIGHT NOW, per ticker:
        # the quote path anchors the day change on their intraday close.
        "daily_frame_gaps": market_data.daily_frame_gaps(),
        # The nightly prune of histories no reader asks for any more:
        # {date, tickers, rows, removed: {ticker: rows}}; null until the
        # first pass of this process (it runs with the day's first
        # maintenance tick).
        "price_store_prune": maintenance.last_price_prune,
        "server_time": datetime.now(tz=timezone.utc).isoformat(),
    }


# The deploy copies the built frontend to backend/static; this process serves
# it, and the API routes above take precedence.
if STATIC_DIR.exists():  # pragma: no cover - only after a build or deploy
    app.mount(
        "/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets"
    )

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        missing = _unknown_api_path(full_path)
        if missing is not None:
            return missing
        target = _safe_static_file(full_path)
        return FileResponse(target or STATIC_DIR / "index.html")
