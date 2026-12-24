"""Opportunity discovery: machine-source a FEW deeply-researched tickers,
from two angles — material gaps in the portfolio's shape ("gap") and
consequence chains of whatever the market is currently excited about
("consequence").

Narrow-and-deep (reworked 2026-07-28; the old funnel was wide-and-shallow —
up to 12 thin candidates a scan whose reasoning lived in the discarded
thinking trace): a planning call turns the deterministic gap profile plus
the stored MARKET narrative into web search queries; ONE cheap triage call
shortlists the strongest few NEW names across all results; each finalist is
quote-validated FIRST (no research spend on a symbol that doesn't exist),
gets its hard facts captured, then earns targeted follow-up searches, real
page fetches (degrading to snippets on refusal, the news idiom) and one
deep reasoning pass whose written rationale — consequence chain, gap
served, valuation numbers, bear case, what to check first — is STORED on
the candidate. The moves advisor lens tests that written case; this module
never ranks. A ticker enters the pool at most once (held, watched,
already-pooled and dismissed names are all skipped), so re-runs only ever
add genuinely new names. On-demand only, like everything LLM in this app.
"""
import logging
import re
from datetime import date, datetime, timedelta, timezone
from itertools import zip_longest

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Candidate, Transaction, WatchlistItem
from app.routers.settings import _set_setting, get_setting
from app.services import cash as cash_service
from app.services import insights
from app.services import llm_providers, market_data, news
from app.services import portfolio as engine
from app.services import risk as risk_service
from app.services.quotes import quote_state

log = logging.getLogger(__name__)

# Dismissal reasons (stored on the candidate, offered as one-tap choices in
# the UI). All but "not_now" are taste patterns future scan planning should
# steer away from. "not_now" was designed as timing, not taste, and fed back
# nothing — until 78 of 88 dismissals in a month were "not now" (2026-09-06
# review E8: at 89% it IS the taste): recent not-now names now ride back as
# a soft pattern for NOT_NOW_MEMORY_DAYS — don't re-pitch them or their
# theme for a while — apart from the hard reasons.
DISMISS_REASONS = {
    "cant_buy": "not buyable on the investor's broker",
    "weak_thesis": "the thesis didn't convince",
    "duplicate_theme": "same theme as what's already held or watched",
    "not_now": "timing only — maybe later",
}

NOT_NOW_MEMORY_DAYS = 42  # how long a "not now" keeps its names and theme off the table

MAX_QUERIES = 6
SEARCH_RESULTS_PER_QUERY = 5
# Fewer, researched: one scan admits at most this many names, each carrying
# a written deep-research rationale. Quality over quantity is the contract.
MAX_NEW_PER_RUN = 3
SHORTLIST_PARSE_CAP = 9  # triage picks parsed, pre known-filter (slack for dups)
MARKET_ARTICLES_FOR_PLANNING = 8
RESULT_SNIPPET_CHARS = 1_500
PLAN_MAX_TOKENS = 32_000  # same think depth as the advisor — rides its budget (raised together 2026-08-01)
TRIAGE_MAX_TOKENS = 6_000  # runs at think="low": it picks, it doesn't reason
# Per-finalist deep pass; the answer IS the rationale. The reasoning trace
# shares this budget (the output cap), and at think=max a model
# spends ~15k tokens thinking before its first answer token — the old 12k
# budget came back EMPTY on two of three finalists (2026-08-29, glm-5.3-flash),
# storing them thin. Sized like the planner's; the answer itself is a few
# hundred tokens, so the headroom costs nothing unless the trace needs it.
RESEARCH_MAX_TOKENS = 32_000
RESEARCH_SEARCHES = 2  # targeted follow-up searches per finalist
RESEARCH_FETCH_SOURCES = 2  # pages actually fetched per finalist
RESEARCH_FETCH_CHARS = 8_000  # per fetched page in the research prompt
# Wall clock for every discovery chat call. The planner and the research pass
# ride the News scope's reasoning level, and at think=max a hosted model takes
# minutes per answer — past the provider's 120 s default, which is where every
# One Button scan from 2026-08-28 to 09-03 died (a read timeout on the plan
# call, the server still billing the abandoned reasoning). Same ceiling as
# the advisor lenses and the news deep dive, for the same reason.
DISCOVERY_TIMEOUT_SECONDS = 600.0

PLAN_SYSTEM = (
    "You design web-search queries for an investor hunting NEW stock "
    "opportunities — names they neither hold nor watch. You receive their "
    "portfolio's gap profile (deterministic facts about its shape) and the "
    "stored market narrative. Produce queries from two angles.\n"
    '"gap": queries that surface quality candidates addressing a MATERIAL '
    "structural gap — a concentration offset, currency balance, missing "
    "defensive ballast — not checkbox diversification into every absent "
    "sector.\n"
    '"consequence": take what the market narrative shows people are excited '
    "or worried about, trace the first- and second-order consequences (who "
    "must buy more of what, whose margins compress, what becomes scarce — "
    "at most two hops from the headline), and write queries that find the "
    "beneficiaries by name.\n"
    "Respond with a single raw JSON object, no code fences and no other "
    'text: {"queries": [{"query": "...", "angle": "gap" or "consequence", '
    '"rationale": "one short sentence — the gap it targets or the chain it '
    'traces"}]}. At most ' + str(MAX_QUERIES) + " queries; fewer, sharper "
    "queries beat many vague ones."
)

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "queries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "angle": {"type": "string", "enum": ["gap", "consequence"]},
                    "rationale": {"type": "string"},
                },
                "required": ["query", "angle", "rationale"],
            },
        }
    },
    "required": ["queries"],
}

TRIAGE_SYSTEM = (
    "You triage web search results for an investor's discovery pool: pick "
    "the FEW strongest NEW candidates worth spending deep research on — "
    "quality over quantity, at most " + str(MAX_NEW_PER_RUN) + " and fewer "
    "is fine. From the numbered results (each tagged with the search angle "
    "and rationale that produced it), choose publicly traded companies (or "
    "ETFs) the tagged angle actually supports. For each: the exchange "
    "ticker in Yahoo Finance notation (US symbols bare, other listings with "
    "their exchange suffix, e.g. HEIA.AS, ADS.DE, GEO.MI), the company "
    "name, a one-sentence reason it earns the research slot, and the number "
    "of the single result that best supports it. When both angles offer "
    "real candidates, cover both. Only name tickers you are confident "
    "exist — omit anything you cannot symbol precisely, and never include "
    "the excluded tickers. Respond with a single raw JSON object, no code "
    'fences and no other text: {"candidates": [{"ticker": "...", "name": '
    '"...", "thesis": "...", "result": 1}]}. An empty list is a fine answer '
    "when the results contain nothing concrete."
)

TRIAGE_SCHEMA = {
    "type": "object",
    "properties": {
        "candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string"},
                    "name": {"type": "string"},
                    "thesis": {"type": "string"},
                    "result": {"type": "integer"},
                },
                "required": ["ticker", "name", "thesis", "result"],
            },
        }
    },
    "required": ["candidates"],
}

RESEARCH_SYSTEM = (
    "You write the research rationale for ONE stock candidate entering an "
    "investor's discovery pool. You receive the portfolio's gap profile, "
    "the stored market narrative, the sourcing angle and lead, hard facts "
    "captured from market data, and web material about the company "
    "(fetched pages and search snippets). Write roughly 150-250 words of "
    "markdown with exactly these five labeled lines/paragraphs and nothing "
    "else:\n"
    "Chain: the consequence chain from the narrative or gap to this "
    "company, hop by hop, at most two hops — if the honest chain is "
    "longer, say so.\n"
    "Fills: the material portfolio gap or narrative consequence this "
    "addresses, against the gap profile.\n"
    "Numbers: the valuation anchors from the facts and material — quote "
    "figures as given, never invent or recompute them; say when one is "
    "missing.\n"
    "Bear case: the strongest reason this is wrong, grounded in the "
    "material.\n"
    "Check first: what to verify before any money moves.\n"
    "Ground every claim in the provided material; where it is thin, say so "
    "plainly instead of padding. No disclaimers."
)


def _parse_json(text: str) -> dict | None:
    """Best-effort object parse of a model answer (shared helper — see
    llm_providers.parse_json_object; the alias keeps this module's tests)."""
    return llm_providers.parse_json_object(text)


def _parse_queries(text: str) -> list[dict]:
    """Validated planner output: [{query, angle, rationale}, ...]."""
    data = _parse_json(text)
    items = data.get("queries") if data else None
    if not isinstance(items, list):  # a model may answer a scalar/obj here
        return []
    out = []
    for q in items:
        if not isinstance(q, dict):
            continue
        query = str(q.get("query") or "").strip()
        if not query:
            continue
        angle = str(q.get("angle") or "").strip().lower()
        if angle not in ("gap", "consequence"):
            angle = "consequence"
        out.append(
            {
                "query": query,
                "angle": angle,
                "rationale": str(q.get("rationale") or "").strip(),
            }
        )
    return out[:MAX_QUERIES]


def _parse_candidates(text: str) -> list[dict]:
    """Validated triage output: [{ticker, name, thesis, result}, ...] where
    ``result`` is the global result number the pick leans on."""
    data = _parse_json(text)
    items = data.get("candidates") if data else None
    if not isinstance(items, list):  # a model may answer a scalar/obj here
        return []
    out = []
    for c in items:
        if not isinstance(c, dict):
            continue
        ticker = str(c.get("ticker") or "").strip().upper()
        # A plausible Yahoo symbol: letters/digits with an optional share
        # class (-B) and exchange .SUFFIX (NOVO-B.CO); anything else is
        # extraction noise.
        if not re.fullmatch(r"[A-Z0-9]{1,8}(-[A-Z0-9]{1,4})?(\.[A-Z0-9]{1,4})?", ticker):
            continue
        try:
            result = int(c.get("result"))
        except (TypeError, ValueError):
            result = 0
        out.append(
            {
                "ticker": ticker,
                "name": str(c.get("name") or "").strip(),
                "thesis": str(c.get("thesis") or "").strip(),
                "result": result,
            }
        )
    return out[:SHORTLIST_PARSE_CAP]


def known_tickers(db: Session) -> set[str]:
    """Everything already on the radar: open holdings, every ticker ever
    traded, the watchlist, and the whole candidates pool in any status —
    the names discovery must never propose again."""
    traded = {t for (t,) in db.execute(select(Transaction.ticker).distinct())}
    watched = {t for (t,) in db.execute(select(WatchlistItem.ticker))}
    pooled = {t for (t,) in db.execute(select(Candidate.ticker))}
    return traded | watched | pooled | {news.MARKET_TICKER}


def gap_profile(db: Session) -> list[str]:
    """Deterministic digest lines describing the portfolio's shape — the
    facts a new position would complement. Shared by the planning prompt
    and the opportunities digest, so both reason from the same profile."""
    base = get_setting(db, "base_currency").strip().upper() or "USD"
    txs = list(
        db.scalars(select(Transaction).order_by(Transaction.date, Transaction.id)).all()
    )
    lines = [
        "PORTFOLIO GAP PROFILE (deterministic; the shape a new position "
        "would complement)"
    ]
    if not txs:
        lines.append("- no transactions recorded — the whole book is a gap")
        return lines

    holdings = engine.build_holdings(txs, base)
    risk = risk_service.build_risk(txs, base)
    cash = cash_service.build_cash_positions(db, base)

    top = sorted(
        (h for h in holdings if h.weight_pct is not None),
        key=lambda h: h.weight_pct,
        reverse=True,
    )[:3]
    if top:
        lines.append(
            "- top positions: "
            + ", ".join(
                f"{h.ticker} {h.weight_pct:.1f}% ({h.sector or 'Other'})" for h in top
            )
        )
    hhi = risk["hhi"]
    eff = risk["effective_positions"]
    lines.append(
        f"- concentration: {len(holdings)} positions, HHI "
        + (f"{hhi:.4f}" if hhi is not None else "n/a")
        + " -> "
        + (f"{eff:.1f}" if eff is not None else "n/a")
        + " effective"
    )
    lines.append(
        "- sector exposure: "
        + (
            ", ".join(f"{s['label']} {s['pct']:.1f}%" for s in risk["sectors"])
            or "n/a"
        )
    )
    lines.append(
        "- currency exposure: "
        + (
            ", ".join(f"{c['label']} {c['pct']:.1f}%" for c in risk["currencies"])
            or "n/a"
        )
    )
    if cash.has_flows:
        lines.append(f"- cash available: {cash.total_base:,.2f} {base}")
    else:
        lines.append("- cash available: not derivable (no deposits recorded)")
    for f in risk["flags"]:
        lines.append(f"- flag ({f['level']}): {f['text']}")
    return lines


def market_narrative(db: Session) -> list[str]:
    """Digest lines for the stored MARKET pseudo-ticker sweep: the mood
    rollup and recent macro headlines with their one-line ratings — the
    excitement whose consequences discovery traces."""
    lines = [
        "MARKET NARRATIVE (stored macro news; what the market is currently "
        "excited or worried about)"
    ]
    m = news.material(db, [news.MARKET_TICKER])[news.MARKET_TICKER]
    rollup = m["rollup"]
    if rollup:
        flip = (
            f" — FLIPPED from {m['prev_label']}" if m["flipped"] else ""
        )
        lines.append(
            f"- market mood: {rollup['label']} (avg {rollup['avg_score']:+.2f} "
            f"over {rollup['analyzed']} analyzed){flip}"
        )
    articles = news.list_articles(db, news.MARKET_TICKER)
    if not articles:
        lines.append(
            "- no MARKET news stored yet — run a news sweep first for a "
            "macro narrative worth tracing"
        )
        return lines
    for a in articles[:MARKET_ARTICLES_FOR_PLANNING]:
        tag = f" [{a.sentiment}]" if a.sentiment else ""
        why = f" — {a.sentiment_rationale}" if a.sentiment_rationale else ""
        lines.append(f"- {a.title or a.url}{tag}{why}")
    return lines


_CRYPTO_PAIR = re.compile(r"-(USD|USDT|EUR|GBP)$")


def _sector_of(ticker: str) -> str:
    """Best-effort sector label, as build_holdings derives it; "" while Yahoo
    gives no answer for the name, so the next list asks again."""
    info = market_data.get_info(ticker) or {}
    if info.get("sector"):
        return info["sector"]
    if info.get("quoteType") == "CRYPTOCURRENCY" or _CRYPTO_PAIR.search(ticker):
        return "Crypto"
    # A failed lookup is {} or a lone null field: not "has no sector".
    return "Other" if any(v is not None for v in info.values()) else ""


def ensure_sectors(db: Session) -> None:
    """Backfill sector on pending candidates that lack one — rows created
    before the column, or freshly scanned (run() leaves it blank to keep the
    network off its hot path). market_data.get_info is cached, so this is a
    one-time lookup per ticker; resolved candidates are skipped (not grouped)."""
    missing = db.scalars(
        select(Candidate).where(Candidate.status == "new", Candidate.sector == "")
    ).all()
    if not missing:
        return
    for c in missing:
        c.sector = _sector_of(c.ticker)
    db.commit()


def dismissed_patterns(db: Session, today: date | None = None) -> list[str]:
    """Prompt lines teaching the scan planner the investor's dismissal taste:
    dismissed candidates grouped by stored reason (hard patterns), plus the
    names passed on "not now" inside NOT_NOW_MEMORY_DAYS as a soft pattern
    (decision D4). Empty when no dismissal carries a reason yet."""
    rows = db.scalars(
        select(Candidate)
        .where(
            Candidate.status == "dismissed",
            Candidate.dismiss_reason.is_not(None),
        )
        .order_by(Candidate.resolved_at.desc())
        .limit(60)
    ).all()
    today = today or date.today()
    cutoff = today - timedelta(days=NOT_NOW_MEMORY_DAYS)
    by_reason: dict[str, list[str]] = {}
    not_now: list[str] = []
    for c in rows:
        if c.dismiss_reason not in DISMISS_REASONS:
            continue
        if c.dismiss_reason == "not_now":
            resolved = c.resolved_at.date() if c.resolved_at is not None else today
            if resolved >= cutoff and len(not_now) < 20:
                not_now.append(c.ticker)
            continue
        by_reason.setdefault(c.dismiss_reason, []).append(c.ticker)
    if not by_reason and not not_now:
        return []
    lines = [
        "",
        "The investor dismissed these earlier candidates, with why — read the "
        "reasons as taste and don't propose more of the same pattern:",
    ]
    for reason, tickers in by_reason.items():
        lines.append(f"- {DISMISS_REASONS[reason]}: {', '.join(tickers)}")
    if not_now:
        lines.append(
            f"- passed on for now (in the last {NOT_NOW_MEMORY_DAYS} days — not "
            "a verdict on the thesis, but don't re-pitch these names or lean on "
            f"their theme again this soon): {', '.join(not_now)}"
        )
    return lines


def candidate_facts(ticker: str) -> dict[str, float | None]:
    """Hard facts for a freshly validated candidate, captured once at scan
    time so the pool shows substance without any quota spend. Best-effort:
    a thin listing or a failed info fetch just yields no facts."""
    try:
        f = insights.fundamentals(ticker)
    except Exception:
        log.warning("discovery facts fetch failed for %s", ticker)
        return {}
    return {
        "market_cap": f.get("market_cap"),
        "pe_ratio": f.get("trailing_pe") or f.get("forward_pe"),
        "dividend_yield_pct": f.get("dividend_yield_pct"),
        "week52_low": f.get("fifty_two_week_low"),
        "week52_high": f.get("fifty_two_week_high"),
    }


def list_candidates(db: Session, status: str | None = None) -> list[Candidate]:
    """Stored candidates, newest first, optionally one funnel status."""
    stmt = select(Candidate).order_by(Candidate.id.desc())
    if status is not None:
        stmt = stmt.where(Candidate.status == status)
    return list(db.scalars(stmt).all())


def _facts_line(facts: dict) -> str:
    """The captured hard facts as one prompt line, n/a where missing."""
    def fmt(v, suffix=""):
        return f"{v:,.2f}{suffix}" if v is not None else "n/a"

    return (
        f"market cap {fmt(facts.get('market_cap'))}, "
        f"P/E {fmt(facts.get('pe_ratio'))}, "
        f"dividend yield {fmt(facts.get('dividend_yield_pct'), '%')}, "
        f"52w range {fmt(facts.get('week52_low'))}-{fmt(facts.get('week52_high'))}"
    )


def _research_candidate(
    db: Session,
    model: str,
    think,
    prop: dict,
    price_line: str,
    facts: dict,
    context: str,
) -> str | None:
    """The deep-research pass for one validated finalist: targeted follow-up
    searches, real page fetches (degrading to the search snippet on refusal
    — the news idiom; ~10%/day of fetches fail on bot-hostile domains), then
    one reasoning call whose answer is the stored rationale.

    Failure-tolerant by design: any provider error, including a rate limit,
    returns None and the candidate is stored without a rationale rather than
    lost — the scan already spent searches finding it. A timeout or an empty
    answer first earns one degraded retry (``llm_providers.chat_degrading``).
    """
    ticker, name = prop["ticker"], prop["name"]
    label = f"{name} ({ticker})" if name else ticker
    material: list[dict] = []
    if prop.get("evidence_url"):
        material.append(
            {
                "url": prop["evidence_url"],
                "title": prop.get("evidence_title") or "",
                "snippet": prop.get("evidence_content") or "",
            }
        )
    for query in (
        f"{label} stock analysis outlook",
        f"{label} stock risks bear case",
    )[:RESEARCH_SEARCHES]:
        try:
            results = llm_providers.web_search(db, query, max_results=3)
        except llm_providers.ProviderError as exc:
            log.warning("research search failed for %s (%r): %s", ticker, query, exc)
            continue
        for r in results:
            if r.get("url") and all(m["url"] != r["url"] for m in material):
                material.append(
                    {
                        "url": r["url"],
                        "title": r.get("title") or "",
                        "snippet": (r.get("content") or "")[:RESULT_SNIPPET_CHARS],
                    }
                )

    blocks: list[str] = []
    fetched = 0
    for i, m in enumerate(material, 1):
        text, kind = m["snippet"], "search snippet"
        if fetched < RESEARCH_FETCH_SOURCES:
            fetched += 1
            try:
                page = llm_providers.web_fetch(db, m["url"])
                full = (page.get("content") or "").strip()
                if full:
                    text, kind = full[:RESEARCH_FETCH_CHARS], "fetched page"
                    m["title"] = page.get("title") or m["title"]
            except llm_providers.ProviderError as exc:
                log.warning("research fetch failed for %s: %s", m["url"], exc)
        if text:
            blocks.append(f"[{i}] {m['title'] or m['url']} ({m['url']}) — {kind}\n{text}")

    prompt = (
        context
        + f"\n\nCandidate: {label}\n"
        + f"Sourcing angle: {prop['angle']} — {prop['theme']}\n"
        + f"Triage lead: {prop['thesis']}\n"
        + price_line
        + "\nFacts (captured from market data): " + _facts_line(facts)
        + "\n\nWeb material:\n\n"
        + ("\n\n".join(blocks) if blocks else "(no material could be gathered — say so)")
    )
    try:
        answer = llm_providers.chat_degrading(
            db,
            model,
            think,
            RESEARCH_SYSTEM,
            prompt,
            max_tokens=RESEARCH_MAX_TOKENS,
            timeout=DISCOVERY_TIMEOUT_SECONDS,
            usable=lambda a: bool(news.strip_think(a).strip()),
            label=f"discovery research ({ticker})",
        )
    except llm_providers.ProviderError as exc:
        log.warning("research call failed for %s: %s", ticker, exc)
        return None
    if not answer:  # unusable twice — already logged by the helper
        return None
    return news.strip_think(answer).strip()


LAST_SCAN_KEY = "discovery_last_scan_at"


def last_scan_at(db: Session) -> datetime | None:
    """When the last successful scan finished (naive UTC) — the One Button's
    cooldown anchor. None before the first stamped scan."""
    raw = get_setting(db, LAST_SCAN_KEY).strip()
    try:
        return datetime.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def run(db: Session) -> dict[str, int]:
    """One discovery scan (see ``_scan``). A successful scan — including one
    that surfaced nothing — stamps ``LAST_SCAN_KEY``, the One Button's
    cooldown anchor; manual scans stamp too, so any fresh scan resets the
    clock. A raised scan stamps nothing and the next press retries."""
    counts = _scan(db)
    _set_setting(
        db,
        LAST_SCAN_KEY,
        datetime.now(timezone.utc).replace(tzinfo=None).isoformat(),
    )
    db.commit()
    return counts


def _scan(db: Session) -> dict[str, int]:
    """One discovery scan: plan queries, search, triage a shortlist, then
    quote-validate and deep-research each finalist before storing it.

    Returns {"queries", "proposed", "skipped_known", "shortlisted",
    "researched", "dropped_invalid", "added"}. Raises ProviderError when the
    integration is off/unconfigured, the planning or triage call fails (each
    gets one degraded retry first — ``llm_providers.chat_degrading``), or every search
    fails; a single failed search — or a failed research pass, which stores
    the finalist without a rationale — is logged and survived.
    """
    # Gate both integrations up front: the pipeline needs web search AND the
    # chat model, so fail before spending a planning call if either is off.
    llm_providers.require_llm(db)
    if not llm_providers.web_enabled(db):
        raise llm_providers.ProviderError(
            "News web search is off — enable it on the Settings page; discovery "
            "needs it to find candidates."
        )
    model, think = news.llm_config(db)  # pipeline calls ride the News model
    known = known_tickers(db)
    known_line = ", ".join(sorted(known))
    gap_lines = gap_profile(db)
    narrative_lines = market_narrative(db)

    plan_prompt = "\n".join(
        gap_lines
        + [""]
        + narrative_lines
        + [
            "",
            "Already held, watched or previously considered (never target "
            "these): " + known_line,
        ]
        + dismissed_patterns(db)
    )
    answer = llm_providers.chat_degrading(
        db,
        model,
        think,
        PLAN_SYSTEM,
        plan_prompt,
        schema=PLAN_SCHEMA,
        max_tokens=PLAN_MAX_TOKENS,
        timeout=DISCOVERY_TIMEOUT_SECONDS,
        usable=lambda a: bool(_parse_queries(a)),
        label="discovery plan",
    )
    queries = _parse_queries(answer) if answer else []
    if not queries:
        raise llm_providers.ProviderError(
            "The model produced no usable search queries — try again."
        )

    # Search every query, pooling the results under GLOBAL numbers so one
    # triage call can weigh all of them together (this replaced a per-query
    # extraction call — 8 think-high calls whose reasoning was discarded).
    pool: list[dict] = []  # {"query": q, "url", "title", "content"}
    completed = 0  # queries whose search ran without erroring
    last_error: llm_providers.ProviderError | None = None
    for q in queries:
        try:
            results = llm_providers.web_search(
                db, q["query"], max_results=SEARCH_RESULTS_PER_QUERY
            )
        except llm_providers.ProviderError as exc:
            log.warning("discovery search failed for %r: %s", q["query"], exc)
            last_error = exc
            continue
        completed += 1
        for r in results:
            pool.append({"query": q, **r})

    # Surface the error only when EVERY search failed — an empty result from
    # a query that did run is a legitimate "nothing today", not a failure.
    if not completed and last_error is not None:
        raise last_error

    counts = {
        "queries": len(queries),
        "proposed": 0,
        "skipped_known": 0,
        "shortlisted": 0,
        "researched": 0,
        "dropped_invalid": 0,
        "added": 0,
    }
    if not pool:
        return counts

    blocks = [
        f"[{i}] (angle: {r['query']['angle']} — {r['query']['rationale']}) "
        + (r.get("title") or r["url"])
        + "\n"
        + (r.get("content") or "")[:RESULT_SNIPPET_CHARS]
        for i, r in enumerate(pool, 1)
    ]
    triage_prompt = (
        "Excluded tickers (already held, watched or considered): "
        + known_line
        + "\n\nSearch results:\n\n"
        + "\n\n".join(blocks)
    )
    # think="low" on purpose: triage picks names for the research slots; the
    # deep reasoning happens per finalist, where the output is kept. An
    # answer that is no JSON object at all earns one re-roll; an empty
    # candidate list is a legitimate "nothing today".
    answer = llm_providers.chat_degrading(
        db,
        model,
        "low",
        TRIAGE_SYSTEM,
        triage_prompt,
        schema=TRIAGE_SCHEMA,
        max_tokens=TRIAGE_MAX_TOKENS,
        timeout=DISCOVERY_TIMEOUT_SECONDS,
        usable=lambda a: _parse_json(a) is not None,
        label="discovery triage",
    )
    picks = _parse_candidates(answer) if answer else []
    counts["proposed"] = len(picks)

    fresh: list[dict] = []
    seen: set[str] = set()
    for c in picks:
        if c["ticker"] in known or c["ticker"] in seen:
            counts["skipped_known"] += 1
            continue
        seen.add(c["ticker"])
        r = pool[c["result"] - 1] if 0 < c["result"] <= len(pool) else {}
        q = r.get("query") or {"angle": "consequence", "rationale": ""}
        fresh.append(
            {
                **c,
                "angle": q["angle"],
                "theme": q["rationale"],
                "evidence_url": r.get("url") or "",
                "evidence_title": r.get("title") or "",
                "evidence_content": (r.get("content") or "")[:RESULT_SNIPPET_CHARS],
            }
        )
    if len(fresh) > MAX_NEW_PER_RUN:
        # Interleave the angles before cutting so neither crowds the other
        # out of the few research slots.
        gap = [p for p in fresh if p["angle"] == "gap"]
        consequence = [p for p in fresh if p["angle"] != "gap"]
        fresh = [
            p
            for pair in zip_longest(gap, consequence)
            for p in pair
            if p is not None
        ][:MAX_NEW_PER_RUN]
    counts["shortlisted"] = len(fresh)

    # Validate FIRST — no research spend on a symbol that doesn't resolve to
    # a live quote (an LLM-invented ticker dies here, before any fetch).
    quotes = market_data.get_quotes([p["ticker"] for p in fresh])
    now = datetime.now(timezone.utc)
    context = "\n".join(gap_lines + [""] + narrative_lines)
    for p in fresh:
        ccy, price, _ = quote_state(p["ticker"], quotes.get(p["ticker"]) or {})
        if not price:  # None or a degenerate 0.0 — no usable live quote
            log.info("discovery dropped %s — no quote resolved", p["ticker"])
            counts["dropped_invalid"] += 1
            continue
        facts = candidate_facts(p["ticker"])
        rationale = _research_candidate(
            db,
            model,
            think,
            p,
            f"Live quote: {price:,.2f} {ccy}",
            facts,
            context,
        )
        if rationale:
            counts["researched"] += 1
        db.add(
            Candidate(
                ticker=p["ticker"],
                name=p["name"],
                source=p["angle"],
                theme=p["theme"],
                thesis=p["thesis"],
                evidence_url=p["evidence_url"],
                evidence_title=p["evidence_title"],
                rationale=rationale,
                last_price=price,
                currency=ccy,
                status="new",
                created_at=now,
                **facts,
            )
        )
        counts["added"] += 1
    db.commit()
    return counts
