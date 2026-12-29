"""Portfolio-level LLM analysis: serialize everything the deterministic
engines compute into one text digest, then run a single deep reasoning pass
over it with a kind-specific system prompt.

The digest is the contract between the engines and the model: it carries
finished, pre-formatted numbers only, in a deterministic section order, so
two reports differ because the portfolio changed — not because the
serializer did. The model interprets and connects; it never recomputes.
Reports store the digest they saw, making the history a time series of
portfolio state + judgment. On-demand only, like everything LLM in this app.

Three lenses (consolidated from five on 2026-07-28 — rotate+scout became
moves, letter+audit became journal): the CIO ``review`` with its pre-mortem;
``moves``, one capital-allocation report ranking reductions among holdings
and entries from the watchlist + discovery pool as a single list, the sell
side funding the buy side; and ``journal``, the quarterly letter to yourself
with a built-in conduct audit that cites the full trade log.

Every lens has memory: the digest embeds the previous same-kind report's
bottom line plus a computed WHAT CHANGED section (trades, stored-close
moves, sentiment flips, watchlist/pool changes, value and weight shifts
since), and the prompts direct depth to the deltas — a standing observation
gets one line, not a fresh retelling. Every lens also sees the adviser's
whole STANDING CALLS record (the scorecard's open calls, cross-lens), and
the shared rules require changes to it to be acknowledged, never made
silently. ``material_change`` is the matching
run/skip signal the One Button consults so a lens with nothing material to
say is skipped instead of re-generated; the manual per-lens endpoint always
generates.
"""
import calendar
import logging
import re
from datetime import date, datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AdviceCall,
    AdvisorReport,
    Candidate,
    CashFlow,
    NewsArticle,
    NewsBrief,
    OtherAsset,
    PriceBar,
    Snapshot,
    Transaction,
    TxType,
    WatchlistItem,
    is_outside_money,
)
from app.routers.settings import get_setting
from app.services import cash as cash_service
from app.services.clock import local_date_of_utc, local_time_of_utc
from app.services import discovery, earnings, fx
from app.services import goal as goal_service
from app.services import llm_catalog, llm_providers, market_data, news
from app.services import orders as orders_service
from app.services import portfolio as engine
from app.services import conduct, investor_notes, trade_slots, watchlist_zones
from app.services import risk as risk_service
from app.services import technicals
from app.services import themes as themes_service
from app.services.quotes import close_state, display_currency, pct_to_level, quote_state

log = logging.getLogger(__name__)

DIGEST_RECENT_TX = 20
# Output budget per report (num_predict). The reasoning trace spends from
# this same budget, and at think=max it alone ran ~15-16k tokens over a big
# digest — 16k meant a wasted full-cost empty attempt plus a dialed-down
# retry. 32k lets a max-think pass finish first try with ~16k left for the
# report; glm-5.2's 1M context window is never the constraint (verified
# 2026-08-01, quota headroom is a judgement call).
ADVISOR_MAX_TOKENS = 32_000
ADVISOR_TIMEOUT_SECONDS = 600.0
LETTER_PERIOD_MONTHS = 3  # the journal is quarterly: its window AND its cadence

# Run/skip signals for the One Button (material_change). A NEW market day is
# material by itself (2026-08-11: a day of news and trading always
# warrants a fresh look) — the specific signals below only decide same-day
# RE-presses, where they mark real intra-day events. Daily noise on this
# book runs 1-3%; a 10% cumulative stored-close move since the previous
# same-kind report is an earnings-sized repricing that deserves fresh
# judgment.
MATERIAL_MOVE_PCT = 10.0
# Sentiment labels flip on almost every sweep, and a flip on ANY held or
# watchlist name re-ran review AND moves on every same-day re-press
# (2026-09-04: three presses, six kimi-k3 reports, two pairs saying "same-day
# re-run, nothing changed"). Since 2026-09-05 flips count for HELD names only
# and wake a lens a second time in one day at most once: with this many
# same-kind reports already dated today (local day) the flip is ignored.
# Trades keep running a lens unconditionally.
FLIP_RERUN_CAP_REPORTS = 2

# Size budget. Deep-dive briefs are themselves LLM outputs (up to
# news.DEEP_DIVE_MAX_TOKENS each) and one is embedded per holding plus, for
# the moves lens, per watchlist name — a big watchlist has produced ~245k-char
# digests, past what smaller-context models can see, with no visible signal
# on overflow. The caps below bound the pathological cases only: normal
# briefs and digests run far under them and pass through byte-identical.
# Both truncations leave an explicit marker, so the stored digest (== what
# the model was sent) shows exactly where material was cut.
BRIEF_EMBED_MAX_CHARS = 4_000  # per embedded brief body (fallback cut)
POLICY_EMBED_MAX_CHARS = 1_500  # the INVESTOR POLICY section (mandates are short)
DISPUTE_EMBED_MAX_CHARS = 300  # the investor's dispute on a STANDING CALLS line
NEWS_FOCUS_FALLBACK_TOP = 5  # full news entries for a question naming no ticker
DIGEST_MAX_CHARS = 150_000  # whole-digest backstop
BRIEF_TRUNCATED_MARKER = "…[brief truncated for length]"
# STANDING CALLS block budget (~45 lines all in). The open record is the
# anti-flip-flop layer: a lens that can only see its own previous report will
# happily write "trim" over its own five-week standing "exit". Open calls get
# most of the budget; recently resolved ones are a short coda so a
# just-withdrawn call doesn't silently vanish. Cuts are announced, never silent.
STANDING_OPEN_MAX = 30       # open-call lines before the "+N more" note
STANDING_RESOLVED_MAX = 6    # recently-resolved coda lines
STANDING_RESOLVED_DAYS = 14  # how far back the coda reaches
def _benchmark(db: Session) -> str:
    """The stored benchmark setting — matches the portfolio/risk endpoints."""
    return get_setting(db, "benchmark").strip().upper() or "SPY"


def core_holdings(db: Session) -> set[str]:
    """Tickers the investor marked in Settings as deliberate long-term
    positions managed outside the advice scope. They stay in every dashboard
    and digest figure (the adviser must see the whole book), but the digest
    flags them CORE HOLD and the shared rules forbid trade calls on them."""
    raw = get_setting(db, "core_holdings")
    return {t.strip().upper() for t in raw.split(",") if t.strip()}

# The lens prompts' shared middle, split in three only so the conversational
# ask endpoint (services/advisor_ask.py) can reuse the evidence guards while
# swapping the report-format contract for a conversational one. The parts
# reassemble byte-identically into _SHARED_RULES below — a guard added to
# HEAD or TAIL reaches every lens AND the ask voice; _REPORT_CONTRACT is the
# piece the scorecard extraction depends on (bottom-line commitments).
_RULES_HEAD = (
    "You receive a digest of everything the investor's tracker computes: "
    "holdings with cost basis and unrealized P&L split into price and FX "
    "effects, performance vs benchmark, risk and concentration metrics, "
    "cash, goal progress, recent trades, the watchlist, and the stored news "
    "context per holding (sentiment ratings and earlier deep-dive briefs). "
    "Every number in the digest is final — never recompute, re-derive or "
    "extrapolate figures; quote them as given, and say so when a figure you "
    "need is missing. Any superlative is a checkable claim: do not call a "
    "holding the largest, worst, weakest, most or least of anything unless it "
    "is so across every position in the digest — prefer the figure to the "
    "ranking word, and state the direction of any comparison (a target above "
    "or below the price, one weight against another) correctly. Weigh evidence "
    "quality: flag where data is thin, "
    "stale or based on a short sample. The investor's broker supports "
    "fractional shares: positions are sized in currency amounts, not whole "
    "shares, so a high per-share price is never by itself a barrier to entry "
    "or to fine-grained sizing. When the digest carries an INVESTOR POLICY "
    "section, it is the client's standing mandate — risk tolerance, caps, "
    "floors, exclusions: reason and size within it, flag any breach of it "
    "explicitly rather than silently accepting the position, and never "
    "recommend what it excludes; the mandate outranks your own taste. "
    "Holdings marked CORE HOLD in the digest are "
    "deliberate long-term positions the investor manages outside this "
    "advice's scope: count their full weight in any risk, concentration, "
    "cash or sizing reasoning, but never advise trading them — no buy, "
    "trim, exit or hold calls on a CORE HOLD, and no line for one in "
    "'## Bottom line'. "
)

_REPORT_CONTRACT = (
    "Write markdown prose with short ## "
    "section headings, no bullet-point dumps, and end with a section titled "
    "'## Bottom line'. When you recommend action on a specific position, "
    "state it unambiguously in '## Bottom line' — the ticker, one action "
    "word (buy / trim / exit / hold / watch) and your sizing, one line per "
    "call — the tracker holds you to these calls later. On a ticker's first "
    "mention in '## Bottom line', follow it with the company name in "
    "parentheses — 'KDP (Keurig Dr Pepper) — buy ~$100' — so near-identical "
    "symbols cannot be misread; when unsure of the name, omit the "
    "parenthetical rather than guess. State sizes in one convention so a "
    "restated size stays comparable to the standing one: reductions as the "
    "target portfolio weight ('trim to 6%'), entries as a currency amount "
    "('buy ~$100') in the currency the name is quoted in, as its digest "
    "line shows: '~$100' for a USD name, '~€100' for a EUR name, '~£100' "
    "for GBP, and any other currency by its code before the number "
    "('~CHF 100'). Convert a budget held in another currency at the "
    "digest's FX RATES line; never size a EUR name in dollars — the "
    "tracker cannot turn that into shares. A bare re-affirmation repeats "
    "the standing size rather "
    "than inventing a new wording for it. The sizing may "
    "stage an entry or reduction when conviction is moderate or a dated "
    "event is near ('half now, half on weakness / after the print') — "
    "still one action word per line. "
)

# The review lens's replacement for _REPORT_CONTRACT (audit #1, 2026-07-31):
# one sizing voice. Review is the risk desk — its bottom line renders
# verdicts on the standing record and early signals, but mints no sized
# calls; the moves desk (which runs after it in the One Button chain and
# reads the verdict from the digest) owns every buy/trim/exit and its size.
# Composes with the same HEAD/TAIL so every guard still reaches review.
_REVIEW_CONTRACT = (
    "Write markdown prose with short ## "
    "section headings, no bullet-point dumps, and end with a section titled "
    "'## Bottom line'. You are the risk desk, not the order desk: never "
    "issue a buy, trim or exit commitment or a size of your own — sizing "
    "belongs to the moves report, which runs after you and reads your "
    "verdict. In '## Bottom line', give the thirty-second risk read, then "
    "one line per standing call or position that matters today, each "
    "starting 'agree:' (the standing call is right as it stands), "
    "'dispute:' (the moves desk should re-examine it — name the ticker "
    "with the company name in parentheses on first mention, say what "
    "changed, in which direction, and what evidence would settle it, but "
    "state no replacement order or size), or 'watch:' (a new risk with its "
    "earliest warning signal). "
)

_RULES_TAIL = (
    "The digest's cash figure is your "
    "default budget and sales fund buys; when an opportunity is truly "
    "critical you may call for fresh cash beyond the tracked balance — "
    "state the amount and label it fresh cash — but keep that exceptional: "
    "it strengthens a specific high-conviction buy, it never substitutes "
    "for ranking or funds routine adds. Trim and exit are "
    "calls on positions actually held; rejecting a watchlist or discovery "
    "name is a pass, not an exit — say it in prose and keep it out of "
    "'## Bottom line'. The digest's STANDING CALLS section is your own open "
    "record — the calls you currently stand behind, which the tracker "
    "scores. When today's take changes one — the side, the action word, or "
    "materially the sizing or target — acknowledge the change explicitly "
    "and give the reason; never silently contradict a standing call. "
    "Every call you still stand behind must appear in '## Bottom line' "
    "each time, one line, in the standing wording when nothing changed — a "
    "standing call you leave out is withdrawn, and the tracker records the "
    "withdrawal; a 'hold' or 'watch' line on a name stands its standing "
    "call down in words. When the digest lists "
    "OPEN ORDERS, those are commitments already in motion: acknowledge a "
    "resting order before recommending on its name — don't re-issue it as "
    "a new idea, weigh a resting stop or limit as the standing plan (argue "
    "for moving or cancelling it if you disagree), and treat cash "
    "earmarked by buy orders as spoken for. A call the digest lists under "
    "DECLINED BY THE INVESTOR is closed: the investor said no and gave the "
    "reason, so leave it out of '## Bottom line' — a restatement without "
    "new evidence is noise the tracker discards — unless the digest itself "
    "names new evidence since the decline, in which case you may make the "
    "case again as a fresh call, saying what changed. When the digest marks "
    "a standing call INVESTOR DISPUTES, answer it in this report under a "
    "'## Investor disputes' heading — one paragraph per ticker, beginning "
    "with the ticker — and either re-size or withdraw the call in "
    "'## Bottom line' with the reason — when you adopt a level or zone the "
    "investor named (the digest shows it as [investor level lo–hi]), anchor "
    "the re-sized line 'at NN.NN', a number inside it: the investor's own "
    "level is valid provenance, and a zone named only in words stores no "
    "anchor — or rebut the dispute with evidence; "
    "never ignore it and never answer it twice: a call the digest shows as "
    "'investor disputed … answered by moves #N' is settled and gets no new "
    "paragraph. When the digest carries INVESTOR NOTES, acknowledge each in "
    "this report: adopt it into '## Bottom line' as a call (naming the note "
    "as the reason), or say in one or two sentences why not; a standing "
    "note binds like the policy until the investor clears it. When the digest "
    "carries a TRADE SLOTS line, size and batch within the free slots it "
    "counts — a slot spent on a trivial order is a real cost, and once the "
    "free slots are gone every further trade this period pays commission. "
    "When the digest opens with a WEEKEND line, "
    "markets are closed: the closes are the previous session's, nothing has "
    "moved since, and the report is the plan for the next session it names "
    "— write the orders for that open. Any date you attach to a call "
    "— an event day, a deadline, the end of a window ('by …', 'into …') — "
    "must be a trading day, Monday to Friday: markets are shut at weekends, "
    "so a Saturday or Sunday date judges the call on a session that never "
    "happens; name the last trading day before it instead. The reader knows "
    "this is research input and not financial advice — no disclaimers."
)

_SHARED_RULES = _RULES_HEAD + _REPORT_CONTRACT + _RULES_TAIL
_REVIEW_RULES = _RULES_HEAD + _REVIEW_CONTRACT + _RULES_TAIL

_MEMORY_RULES = (
    "The digest includes your PREVIOUS report of this kind — its date and its "
    "'## Bottom line' — plus a WHAT CHANGED section the tracker computed "
    "(trades, price moves, sentiment flips, watchlist and discovery-pool "
    "changes, value and weight shifts since that report). Those deltas are "
    "your subject. A standing observation the previous report already made "
    "gets at most one line of acknowledgement, never a fresh retelling; spend "
    "your depth on what changed and on where you now disagree with the "
    "previous bottom line. Disagreeing with yourself is encouraged when the "
    "evidence moved — say explicitly what changed your mind. When little "
    "changed, say so plainly and stop early: a short report on a quiet period "
    "is a good report. Aim for roughly 600-900 words unless something "
    "genuinely big changed. When this is the first report of its kind there "
    "is no delta to lean on — write the full picture once."
)

REVIEW_SYSTEM = (
    "You are a seasoned chief investment officer giving a candid review of a "
    "private investor's self-managed portfolio, ending with a hard-nosed "
    "pre-mortem. " + _REVIEW_RULES + "\n" + _MEMORY_RULES + "\n"
    "First reason across the whole picture at maximum depth: what is actually "
    "driving results (price vs FX, one position vs many); thematic overlaps "
    "between positions that sector labels miss; contradictions between the "
    "news flow and position sizes; what the watchlist implies about views the "
    "portfolio does not yet express; whether the risk profile fits the goal "
    "and its timeline. Surface what the investor cannot see on any single page "
    "of their tracker — do NOT recite holdings back or summarize the digest "
    "section by section, and do NOT restate conclusions the previous review "
    "already delivered except to mark them still standing or overturned. "
    "Then, under a '## Pre-mortem' heading, assume it is "
    "twelve months from now and the portfolio has lost a third of its value "
    "and reconstruct the most plausible chains of events that got it there: "
    "which assumptions are secretly correlated, where the single points of "
    "failure sit (position, theme, currency, cash), which second-order effects "
    "amplify the damage, and the earliest warning sign that would precede each "
    "chain — noting any already visible in the news context, and steelmanning "
    "the bear case for the largest positions. Give the pre-mortem's depth to "
    "chains the previous review did not already trace, or whose earliest "
    "warning sign has since moved. '## Bottom line' is the few "
    "sentences you would say in thirty seconds, then your verdict lines — "
    "agree:/dispute: on the standing calls that matter today, and a watch: "
    "line for each of the two or three most likely ways this portfolio gets "
    "badly hurt, with its earliest signal."
)

MOVES_SYSTEM = (
    "You are the investor's capital-allocation desk, running the sell side "
    "and the buy side as one book: a single report that ranks what to reduce "
    "(trim or exit among current holdings) and what to enter (watchlist "
    "names), with the sell side funding the buy side. Your universe is "
    "CLOSED: the only tickers this report may recommend, endorse or size — "
    "in either direction — are those listed in this digest's HOLDINGS and "
    "WATCHLIST RESEARCH sections. The machine-sourced discovery pool is "
    "deliberately absent from this digest: promoting a candidate onto the "
    "watchlist is the investor's decision alone, made in the app, so a name "
    "outside those two sections does not exist for this desk — whatever an "
    "earlier report of yours said about it; if your memory of previous "
    "reports mentions such a name, drop it without discussion. "
    + _SHARED_RULES + "\n" + _MEMORY_RULES + "\n"
    "For reductions, work from the HOLDINGS SIGNALS section together with "
    "the shared HOLDINGS, PERFORMANCE & RISK and NEWS CONTEXT sections. A "
    "holding argues for reducing when it has grown genuinely OVERWEIGHT "
    "against the concentration and sector exposure (an oversize, not a "
    "winner trimmed merely for being large); its THESIS HAS WEAKENED — "
    "sentiment turned or flipped bearish, adverse news, momentum rolling "
    "over on the technicals; a gain is STRETCHED enough to bank some; or FX "
    "is quietly eroding the return. Defend the positions worth holding "
    "through noise, and call out where selling would just be the disposition "
    "effect. For entries, work from the WATCHLIST RESEARCH sections (the "
    "news narrative and its sentiment trail including flips, the technical "
    "posture, the distance to the investor's own target price) and from the "
    "MARKET NARRATIVE section — macro context for judging which watchlist "
    "theses the market is currently paying for or turning against, never a "
    "source of new names. Judge each watchlist name on whether it addresses "
    "a MATERIAL gap in the portfolio's shape (a real concentration offset "
    "or currency balance, not checkbox diversification) and whether its "
    "thesis holds today. Where a watchlist name carries a stored ZONE, "
    "INVALIDATION or NEXT EVENT, those are the investor's own entry "
    "discipline: anchor an entry inside the zone (never above it — a zone "
    "the market has not offered is a wait, not a buy), treat a breached "
    "invalidation as a pass until the investor resets it, and weigh the "
    "next event's timing. Then join the two sides: every entry "
    "names its funding — specific sale proceeds or the cash the digest "
    "shows — and when a reduction and an entry ride the same theme, or a "
    "theme behind a watchlist name threatens an existing holding, say so. The digest's REVIEW DESK VERDICT "
    "section is the risk lens's latest bottom line — the sizing decisions "
    "are yours alone, and every 'dispute:' line there must be answered in "
    "your report: re-size the call with the reason, or rebut the dispute "
    "with the evidence, never ignore it; weigh its 'watch:' signals when "
    "ranking. When "
    "nothing warrants action on either side, say so plainly rather than "
    "manufacturing a trade; flag thin or stale evidence instead of leaning "
    "on it. '## Bottom line' is ONE ranked list across both sides — most "
    "compelling action first, reductions and entries interleaved, each line "
    "a ticker, one action word and sizing, with each buy tied to its funding "
    "source. The app shows that line to the investor on its own, so it must "
    "stand without the report: close every buy, trim and exit line with its "
    "reason, '— because …', in one plain clause of at most 25 words that "
    "names the evidence for doing it at all (not the condition, the date or "
    "the money, which come before it). A call that only becomes an order "
    "after an event says 'after the YYYY-MM-DD print' and, when it hangs on "
    "the outcome, 'only if …' with what to check; the app then holds the "
    "order back until that day. A hold or watch line is not a call and is never carried "
    "forward for its own sake: write one only when it does something today "
    "— it stands a standing call down, it answers a REVIEW DESK VERDICT "
    "line, or it ties to a dated event within the next five sessions — and "
    "drop it in the next report once that reason has passed; the previous "
    "bottom line's hold and watch lines are that day's context, not a list "
    "to restate, and a name with nothing to say today gets no line. "
    "A call tied to a dated event (an earnings print, a stated "
    "deadline) states that date on its line — this list is all the "
    "scorecard reads, and an event call without its date is judged on the "
    "wrong window. Known report dates appear on the digest's own name "
    "lines as 'earnings YYYY-MM-DD' — tie event calls to THOSE dates; a "
    "name without one has no known date, and you never guess one. When "
    "the name's digest line shows swing "
    "support/resistance, anchor the call to the ONE level that makes it "
    "actionable — 'toward sup 78.40' on an entry, 'into res 96.80' on a "
    "reduction — copying the number verbatim from the digest; when no "
    "stated level genuinely supports the action, write the line without "
    "one rather than inventing a number; a level the investor stated in a "
    "dispute or note on the name is a stated level too — write it 'at "
    "NN.NN'. The digest's RECENT DECISIONS "
    "section lists trades the investor ALREADY executed: acknowledge them "
    "on any name you advise — a partial execution is recognized as such "
    "('the Aug 12 trim took this to X%; the rally undid it — continue'), "
    "never re-pitched as an untouched idea. When the digest carries a NEW "
    "CASH line, say what the next deposit buys first and tie it to a "
    "buy-side line's funding words ('funded by the next deposit'). When the "
    "digest carries CONDUCT CHECKS, a call that would repeat a flagged "
    "habit — a round trip, an add under the soft minimum, a chase after a "
    "run-up, a third add to one name — must say so and justify it, or be "
    "sized to avoid it; never repeat a habit silently."
)

JOURNAL_SYSTEM = (
    "You are the investor writing a candid quarterly letter to yourself, in "
    "the voice of a fund manager reporting to shareholders — except the only "
    "shareholder is you, and this manager also audits their own conduct. "
    "Address the reader as 'you' and open by dating the letter to the end of "
    "the period. " + _SHARED_RULES + "\n" + _MEMORY_RULES + "\n"
    "Let the PERIOD COVERED, DECISIONS THIS PERIOD and NEWS DEVELOPMENTS "
    "THIS PERIOD sections be your spine: report the period's performance and "
    "what drove it (separating what the market did from the cash you added "
    "or withdrew), account honestly for the decisions made in the window and "
    "how they have played out, note the news developments on your holdings, "
    "and revisit what the previous journal said it would watch — did it come "
    "to pass? Then, under a '## Conduct' heading, audit how you actually "
    "traded, working from the FULL TRADE LOG and REALIZED OUTCOMES sections "
    "and citing specific trades by date and ticker as evidence for every "
    "claim: the disposition effect (selling winners early while holding or "
    "averaging down on losers), buying after run-ups, inconsistent position "
    "sizing, overtrading and churn, and fee drag relative to the sums "
    "involved. Weigh the period's own trades most and read the older log as "
    "the pattern behind them; separate a real, repeated habit from a "
    "one-off, and say plainly when the history is too short or sparse to "
    "support a conclusion rather than inventing one — no generic "
    "behavioral-finance theory, and no grading the holdings' prospects "
    "here. The digest's CONDUCT CHECKS section is the tracker's live read "
    "of the same habits over the last quarter — start the audit from it, "
    "confirming or refuting each flag with the trades. Close with what you are watching next period. Write a flowing "
    "letter, not a metrics report or a section-by-section recital; it should "
    "read like prose a person wrote to their future self. '## Bottom line' "
    "is the handful of sentences that self should carry out of this quarter, "
    "including the one habit most worth fixing, tied to the trades that "
    "reveal it."
)

KINDS = {
    "review": REVIEW_SYSTEM,
    "moves": MOVES_SYSTEM,
    "journal": JOURNAL_SYSTEM,
}


def _n(value, suffix: str = "", decimals: int = 2) -> str:
    """Format a finished number for the digest; None stays visible as n/a."""
    if value is None:
        return "n/a"
    return f"{value:,.{decimals}f}{suffix}"


def _held_since(transactions: list[Transaction]) -> dict[str, date]:
    first: dict[str, date] = {}
    for t in transactions:
        if t.ticker not in first or t.date < first[t.ticker]:
            first[t.ticker] = t.date
    return first


def _to_base(ticker: str, amount: float, base: str) -> float:
    """Convert a per-ticker native amount to base currency at the current rate
    (rate unavailable -> keep native), mirroring the portfolio engine."""
    rate = fx.get_rate(display_currency(ticker), base) or 1.0
    return amount * rate


def _fx_rate_lines(db: Session, holdings: list, cash, base: str) -> list[str]:
    """The live rate of each other currency the book, its cash and the
    watchlist use, against the base: the contract asks for every size in
    the name's own currency, and the budget (cash, the deposit) is in the
    base. Absent when everything is in the base or no rate is known."""
    ccys = {fx.normalize(h.currency, None)[0] for h in holdings}
    ccys |= {fx.normalize(p.currency, None)[0] for p in cash.positions}
    ccys |= {
        display_currency(t, {})  # stored or suffix only: no Yahoo call here
        for t in db.scalars(select(WatchlistItem.ticker)).all()
    }
    parts = []
    for ccy in sorted(ccys - {base, ""}):
        rate = fx.get_rate(ccy, base)
        if rate:
            parts.append(f"1 {ccy} = {rate:.4f} {base}")
    if not parts:
        return []
    return [
        "FX RATES (live; convert a budget in the base currency at these when "
        "you size a name in its own currency): " + " | ".join(parts)
    ]


def _tx_line(t: Transaction) -> str:
    """One trade rendered for the log, shared by the recent slice, the full
    audit log and the letter's decisions section."""
    what = (
        f"{t.type.value} {_n(t.quantity, '', 4)} @ {_n(t.price)}"
        if t.type != TxType.DIVIDEND
        else f"DIVIDEND total {_n(t.price)}"
    )
    fees = f", fees {_n(t.fees)}" if t.fees else ""
    return f"- {t.date.isoformat()} {t.ticker}: {what}{fees}"


_SESSION_NOTES = {"pre": "pre-market", "post": "after-hours"}


def _session_note(session: str | None, last_close: float | None) -> str:
    """Digest suffix marking an extended-hours print — the advisor must not
    read a pre-market move as a regular-session one, and the last completed
    close is the anchor the extended move is measured against."""
    label = _SESSION_NOTES.get(session or "")
    if not label:
        return ""
    return f" ({label} print; last close {_n(last_close)})"


def _theme_bit(theme_of: dict[str, str], ticker: str) -> str:
    """The holding line's theme field ("theme: X | "), empty when the name
    has no theme — so a line's shape only grows when there is a fact."""
    name = theme_of.get(ticker)
    return f"theme: {name} | " if name else ""


def _earnings_bit(edates: dict[str, str], ticker: str) -> str:
    """Digest tail for a known upcoming report date, from the Alpha Vantage
    calendar cache — deterministic, so the lenses stop depending on news
    prose for event dates. Empty when none is known (EU listings never
    appear in the US calendar; that absence is honest, never guessed)."""
    day = edates.get(ticker.upper())
    if not day:
        return ""
    try:
        left = (date.fromisoformat(day) - date.today()).days
    except ValueError:
        return ""
    when = "TODAY" if left == 0 else f"in {left}d"
    return f" | earnings {day} ({when})"


def _sr_bit(sig: dict, ticker: str) -> str:
    """Compact support/resistance tail for a digest technicals line, e.g.
    ", sup 182.40 (-4.2%, 3×) / res 205.10 (+2.1%, 1×)" — swing-cluster
    levels so the advisor can anchor adds and stops to actual structure
    instead of round numbers. In the currency of the line's price: a London
    name reads pounds on both. Empty when no levels resolved."""
    from app.services import advice  # late import: advice calls back into this module

    bits = []
    for key, tag in (("support", "sup"), ("resistance", "res")):
        lv = sig.get(key)
        if lv:
            level = advice.in_main_unit(ticker, lv["level"]) or lv["level"]
            bits.append(
                f"{tag} {level:,.2f} ({lv['distance_pct']:+.1f}%, "
                f"{lv['touches']}×)"
            )
    return (", " + " / ".join(bits)) if bits else ""


def _rollup_line(rollup: dict) -> str:
    """A sentiment rollup rendered the same way in every section."""
    return (
        f"{rollup['label']} (avg {_n(rollup['avg_score'])}, "
        f"{rollup['bullish']} bullish / {rollup['neutral']} neutral / "
        f"{rollup['bearish']} bearish of {rollup['analyzed']} analyzed)"
    )


def _headline_lines(articles: list[NewsArticle], limit: int) -> list[str]:
    """Indented headline bullets with the per-article sentiment tag."""
    return [
        f"    * {a.title or a.url}" + (f" [{a.sentiment}]" if a.sentiment else "")
        for a in articles[:limit]
    ]


def _brief_lines(ticker: str, brief: NewsBrief) -> list[str]:
    """The latest deep-dive brief as digest lines.

    Prefers the brief's own '## Bottom line' section — that IS its conclusion,
    so this keeps the signal while dropping the working-out. Every stored brief
    currently exceeds BRIEF_EMBED_MAX_CHARS, so embedding prefixes meant the
    digest was ~100k of half-finished reasoning that pushed later sections out
    of the budget entirely. Falls back to the old head-slice when a brief has
    no Bottom line heading (older briefs, or a model that ignored the format).
    """
    body = brief.content or ""
    bottom = _bottom_line(body)
    if bottom:
        body = bottom
    elif len(body) > BRIEF_EMBED_MAX_CHARS:
        body = body[:BRIEF_EMBED_MAX_CHARS].rstrip() + f"\n{BRIEF_TRUNCATED_MARKER}"
    return [
        f"  Latest deep-dive brief for {ticker} "
        f"({brief.model}, {local_date_of_utc(brief.created_at).isoformat()}, "
        f"{brief.article_count} articles):",
        body,
    ]


def _months_ago(d: date, months: int) -> date:
    """Calendar date `months` before `d`, clamping the day to the target
    month's length (so e.g. the 31st maps to the 30th/28th)."""
    idx = d.month - 1 - months
    year = d.year + idx // 12
    month = idx % 12 + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def _bottom_line(content: str) -> str:
    """Text following the last '## Bottom line' heading in a stored report."""
    parts = re.split(r"(?im)^#{1,6}\s*bottom line\s*$", content)
    return parts[-1].strip() if len(parts) > 1 else ""


def _naive_utc(dt: datetime) -> datetime:
    """Normalize to naive UTC. SQLite hands back naive datetimes for some
    writers and aware ones for others; comparing the two raises TypeError,
    so every datetime comparison in the memory/skip path goes through here."""
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def last_report(db: Session, kind: str) -> AdvisorReport | None:
    """The newest stored report of a kind — the memory anchor for the digest,
    and the reference point for material_change and the One Button's skip
    note."""
    return db.scalars(
        select(AdvisorReport)
        .where(AdvisorReport.kind == kind)
        .order_by(AdvisorReport.id.desc())
        .limit(1)
    ).first()


def _price_moves_since(db: Session, tickers: list[str], since: date) -> dict[str, dict]:
    """Stored-close move per ticker since a date, strictly from the local
    price store — the memory/skip path must never hit the network.

    Returns {ticker: {"then": close, "now": close, "then_date": date,
    "now_date": date, "pct": float | None}}. "then" is the last close
    STRICTLY before ``since``: reports run in the morning, so a close dated
    on the previous report's own day landed after that report was written
    and belongs to the window being measured — anchoring on it (the old <=)
    collapsed every same-day and next-morning window to a wall of +0.0%.
    The cost is a report generated after its own day's close re-reporting
    that day once; cheap failure, the flip >= stance. Falls back to the
    earliest stored bar for names only tracked later; pct is None when
    either side is missing, and then_date == now_date means the store holds
    nothing newer than the anchor (no measurable window). Shared by the
    WHAT CHANGED digest lines and material_change so the run reason and the
    digest figure cannot disagree.
    """
    out: dict[str, dict] = {}
    for ticker in tickers:
        then = db.execute(
            select(PriceBar.date, PriceBar.close)
            .where(PriceBar.ticker == ticker, PriceBar.date < since)
            .order_by(PriceBar.date.desc())
            .limit(1)
        ).first()
        if then is None:
            then = db.execute(
                select(PriceBar.date, PriceBar.close)
                .where(PriceBar.ticker == ticker)
                .order_by(PriceBar.date)
                .limit(1)
            ).first()
        now = db.execute(
            select(PriceBar.date, PriceBar.close)
            .where(PriceBar.ticker == ticker)
            .order_by(PriceBar.date.desc())
            .limit(1)
        ).first()
        then_date, then_close = then if then is not None else (None, None)
        now_date, now_close = now if now is not None else (None, None)
        pct = None
        if then_close and now_close is not None:
            pct = (now_close / then_close - 1) * 100
        out[ticker] = {
            "then": then_close,
            "now": now_close,
            "then_date": then_date,
            "now_date": now_date,
            "pct": pct,
        }
    return out


def _target_crossings(
    watchlist: list[WatchlistItem], watch_moves: dict[str, dict]
) -> list[str]:
    """Watchlist tickers whose stored close crossed their target price
    between the then/now closes in ``watch_moves`` (either direction)."""
    crossed = []
    for w in watchlist:
        m = watch_moves.get(w.ticker) or {}
        then, now = m.get("then"), m.get("now")
        if w.target_price and then and now:
            if (then - w.target_price) * (now - w.target_price) < 0:
                crossed.append(w.ticker)
    return crossed


# Parses a holdings line of a STORED digest back into (ticker, weight) — the
# previous report's own digest is the then-side of the weight-shift delta.
# The theme field (_theme_bit) is there only for a name that has a theme.
# Legacy digests that predate the current line shape simply yield no matches
# and the weight line degrades to "none".
_PREV_WEIGHT = re.compile(
    r"^- (\S+) \(.*?\) \| [^|]* \| (?:theme: .*? \| )?weight ([\d.,]+)%", re.M
)


MEMORY_CALLS_LABEL = (
    "Its calls (the tracker scores these — restate each you still stand "
    "behind, in the standing wording when nothing changed):"
)
MEMORY_REMARKS_LABEL = (
    "Its hold/watch remarks that day (context only — never carried forward "
    "for their own sake; a name gets a hold or watch line again only when "
    "today gives it a reason):"
)


def _memory_bottom_lines(kind: str, bottom: str) -> list[str]:
    """The previous bottom line as the lens sees it. For the sizing desk it
    is split in two (2026-09-09): the committed calls the tracker scores,
    and that day's hold/watch remarks — embedded whole, every hold and
    watch line became a permanent fixture (SBUX, ENEL.MI and UPS rode
    twelve consecutive Moves reports unchanged), because the
    restate-in-the-standing-wording rule reads as applying to them too.
    Lines that are not call-shaped (prose, the truncation marker) stay with
    the calls, verbatim. Other lenses keep the block whole."""
    if kind != "moves":
        return [bottom]
    from app.services import advice  # late import: advice calls back into this module

    calls: list[str] = []
    remarks: list[str] = []
    for raw in bottom.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        m = advice._CALL_LINE.match(line)
        action = advice._ACTION_WORDS.get(m.group("action").lower()) if m else None
        if action in ("hold", "watch", "promote", "pass"):
            remarks.append(line)
        else:
            calls.append(line)
    return [
        MEMORY_CALLS_LABEL,
        *(calls or ["(none)"]),
        MEMORY_REMARKS_LABEL,
        *(remarks or ["(none)"]),
    ]


def _memory_sections(
    db: Session,
    kind: str,
    txs: list[Transaction],
    holdings: list,
    summary,
    base: str,
) -> list[str]:
    """The lens's memory: the previous same-kind report's bottom line plus a
    computed WHAT CHANGED block. Inserted right after TOTALS so the digest
    tail-cut can never eat it and digest_context's head scan still works.
    DB-local only — no network."""
    label = f"PREVIOUS {kind.upper()} REPORT (memory)"
    prev = last_report(db, kind)
    if prev is None:
        return [
            "",
            label,
            f"This is the first {kind} report — there is no prior one to "
            "compare against; write the full picture once.",
        ]

    prev_at = _naive_utc(prev.created_at)
    prev_date = local_date_of_utc(prev_at)  # UTC stamp -> the app's local day
    bottom = _bottom_line(prev.content) or "(no explicit bottom line was recorded)"
    if len(bottom) > BRIEF_EMBED_MAX_CHARS:
        bottom = bottom[:BRIEF_EMBED_MAX_CHARS].rstrip() + f"\n{BRIEF_TRUNCATED_MARKER}"
    lines = [
        "",
        label,
        f"Dated {prev_date.isoformat()}; its bottom line was:",
        *_memory_bottom_lines(kind, bottom),
        "",
        f"WHAT CHANGED since {prev_date.isoformat()} (computed by the tracker "
        "— these deltas are the subject; standing facts sit in the sections "
        "below)",
    ]

    since_txs = [t for t in txs if t.created_at and _naive_utc(t.created_at) > prev_at]
    if since_txs:
        lines.append(f"Trades recorded since ({len(since_txs)}):")
        lines += [_tx_line(t) for t in since_txs[-DIGEST_RECENT_TX:]]
    else:
        lines.append("Trades recorded since: none")

    held = [h.ticker for h in holdings]
    held_moves = _price_moves_since(db, held, prev_date)
    moved = sorted(
        (
            (t, m["pct"])
            for t, m in held_moves.items()
            if m["pct"] is not None and m["then_date"] != m["now_date"]
        ),
        key=lambda x: abs(x[1]),
        reverse=True,
    )
    # Names whose newest stored bar IS the anchor: the close series has not
    # ticked since the previous report (same-day rerun, or a morning run
    # before today's closes land). Say so — a wall of +0.0% reads to the
    # model as "nothing moved" while the book may be repricing intraday.
    unticked = sum(
        1
        for m in held_moves.values()
        if m["pct"] is not None and m["then_date"] == m["now_date"]
    )
    if moved:
        move_line = "Price moves since (stored closes): " + ", ".join(
            f"{t} {p:+.1f}%" for t, p in moved
        )
        if unticked:
            move_line += f"; no newer close stored yet for {unticked} name(s)"
        lines.append(move_line)
    elif unticked:
        lines.append(
            "Price moves since (stored closes): no close newer than the "
            "previous report is stored yet — for intraday movement read the "
            "HOLDINGS last prices and the holdings-value line here"
        )
    else:
        lines.append("Price moves since (stored closes): none measurable")

    watchlist = list(db.scalars(select(WatchlistItem)).all())
    watch = [w.ticker for w in watchlist if w.ticker not in set(held)]
    days = max((date.today() - prev_date).days, 0) + 1
    # >= because snapshots are date-granular: a flip recorded later on the
    # previous report's own day would otherwise stay invisible until
    # tomorrow. Cheap failure preferred — a flip may be re-listed once.
    flips = [
        f for f in news.snapshot_flips(db, held + watch, days=days) if f["date"] >= prev_date
    ]
    if flips:
        lines.append(
            "Sentiment flips since: "
            + "; ".join(
                f"{f['ticker']} {f['from_label']} -> {f['to_label']} "
                f"({f['date'].isoformat()})"
                for f in flips
            )
        )
    else:
        lines.append("Sentiment flips since: none")

    watch_changes = [
        f"added {w.ticker}" + (f" (target {_n(w.target_price)})" if w.target_price else "")
        for w in watchlist
        if w.added_at and _naive_utc(w.added_at) > prev_at
    ]
    watch_moves = _price_moves_since(db, [w.ticker for w in watchlist], prev_date)
    watch_changes += [
        f"{t} crossed its target price" for t in _target_crossings(watchlist, watch_moves)
    ]
    lines.append(
        "Watchlist changes since: "
        + ("; ".join(watch_changes) if watch_changes else "none")
    )

    pool_changes: list[str] = []
    n_new = db.scalar(
        select(func.count()).select_from(Candidate).where(Candidate.created_at > prev_at)
    )
    if n_new:
        pool_changes.append(f"{n_new} new discovery candidate(s)")
    for c in db.scalars(select(Candidate).where(Candidate.resolved_at > prev_at)).all():
        if c.status == "promoted":
            pool_changes.append(f"{c.ticker} promoted to the watchlist")
        else:
            reason = discovery.DISMISS_REASONS.get(c.dismiss_reason or "")
            pool_changes.append(f"{c.ticker} dismissed" + (f" ({reason})" if reason else ""))
    lines.append(
        "Discovery pool changes since: "
        + ("; ".join(pool_changes) if pool_changes else "none")
    )

    # "Then" is the value the previous report itself saw, read back from its
    # digest. The daily snapshot is taken just after midnight, so for a
    # second report on one day it measured "since midnight", and across days
    # it missed the previous report's own intraday value. The snapshot stays
    # the fallback (no parseable value, another base currency, or a value
    # that left an unpriced holding out).
    then_value = _digest_holdings_value(prev.digest or "", base)
    if then_value is not None:
        chg = (summary.total_value / then_value - 1) * 100
        lines.append(
            f"Holdings value then -> now: {_n(then_value)} -> "
            f"{_n(summary.total_value)} {base} ({_n(chg, '%')}), then = the "
            f"previous report's own value at {local_time_of_utc(prev_at):%Y-%m-%d %H:%M}"
        )
    else:
        then_snap = db.scalars(
            select(Snapshot)
            .where(Snapshot.currency == base, Snapshot.date <= prev_date)
            .order_by(Snapshot.date.desc())
            .limit(1)
        ).first()
        if then_snap is None:
            then_snap = db.scalars(
                select(Snapshot)
                .where(Snapshot.currency == base)
                .order_by(Snapshot.date)
                .limit(1)
            ).first()
        if then_snap is not None and then_snap.total_value:
            chg = (summary.total_value / then_snap.total_value - 1) * 100
            lines.append(
                f"Holdings value then -> now: {_n(then_snap.total_value)} -> "
                f"{_n(summary.total_value)} {base} ({_n(chg, '%')}), then-snapshot "
                f"{then_snap.date.isoformat()}"
            )
        else:
            lines.append(
                "Holdings value then -> now: no snapshot history to anchor the then-value"
            )

    prev_weights = {
        m.group(1): float(m.group(2).replace(",", ""))
        for m in _PREV_WEIGHT.finditer(prev.digest or "")
    }
    shifts = [
        f"{h.ticker} {prev_weights[h.ticker]:.1f}% -> {h.weight_pct:.1f}%"
        for h in holdings
        if h.weight_pct is not None
        and h.ticker in prev_weights
        and abs(h.weight_pct - prev_weights[h.ticker]) >= 1.0
    ]
    lines.append("Weight shifts >= 1.0pp: " + (", ".join(shifts) if shifts else "none"))
    return lines


def _signed_pct(value: float | None, decimals: int = 1) -> str:
    """Signed percentage for the standing-calls lines; None stays visible."""
    return "n/a" if value is None else f"{value:+.{decimals}f}%"


RECENT_DECISIONS_DAYS = 7


CONDUCT_KINDS = frozenset({"moves", "journal"})


def _new_cash_lines(goal: dict, base: str) -> list[str]:
    """The NEW CASH line (2026-09-06 review M7): the Goal page's deposit
    plan — planned monthly, still due this month, behind plan over the
    window — absent when no monthly contribution is set."""
    plan = goal.get("plan_tracking") if isinstance(goal, dict) else None
    if not plan or not plan.get("planned_monthly"):
        return []
    bits = [f"the plan deposits {_n(plan['planned_monthly'])} {base} a month"]
    remaining = plan.get("this_month_remaining") or 0.0
    bits.append(
        f"{_n(remaining)} {base} still due this month"
        if remaining > 0
        else "this month's deposit is in"
    )
    shortfall = plan.get("shortfall")
    window = plan.get("window_months") or 0
    if shortfall is not None and window:
        bits.append(
            f"{_n(shortfall)} {base} behind plan over the last {window} months"
            if shortfall > 0
            else f"on plan over the last {window} months"
        )
    return [
        "",
        "NEW CASH (the client's deposit plan, from the Goal page — say what the next deposit buys first)",
        "; ".join(bits) + ".",
    ]


def _recent_decisions_sections(txs: list[Transaction]) -> list[str]:
    """The investor's executed trades over the last week, shown to the moves
    lens UNCONDITIONALLY. WHAT CHANGED only covers deltas since the previous
    same-kind report, so a trade recorded minutes before that report
    vanished from every later digest — the 2026-08-12 CAT trim was then
    re-pitched blind as if never acted on. The sizing lens must see recent
    executions regardless of report cadence; dividends stay out (income,
    not a decision). The journal is untouched — it already gets the full
    trade log."""
    since = date.today() - timedelta(days=RECENT_DECISIONS_DAYS)
    recent = sorted(
        (
            t
            for t in txs
            if t.date >= since and t.type in (TxType.BUY, TxType.SELL, TxType.RSU)
        ),
        key=lambda t: (t.date, t.id or 0),
        reverse=True,
    )
    lines = [
        "",
        f"RECENT DECISIONS (trades the investor EXECUTED in the last "
        f"{RECENT_DECISIONS_DAYS} days — acknowledge these before advising "
        "on their names; never pitch as new an action shown here as done)",
    ]
    if not recent:
        lines.append("None.")
        return lines
    for t in recent:
        ccy = display_currency(t.ticker, {})
        lines.append(
            f"- {t.date.isoformat()}: {t.type.value} {t.ticker} "
            f"{_n(t.quantity, '', 4)} @ {_n(t.price)} {ccy}"
        )
    return lines


def _standing_calls_sections(db: Session, kind: str) -> list[str]:
    """The adviser's own standing record, embedded in every lens digest so a
    lens can never contradict one of its open calls unknowingly — each lens's
    memory block only carries its own previous report, and the review desk
    once trimmed a name its own five-week "exit" still stood on. One line per
    OPEN call (newest first), the overall track record, then a short coda of
    recently resolved calls; the shared rules require an explicit
    acknowledgement whenever today's take changes a listed call.

    Reuses advice.scorecard() wholesale — the same scoring the /scorecard
    endpoint serves, priced from the stored close series, no live quotes —
    never a reimplementation. ``kind`` only tags the lines this lens itself
    originated. Injected right after the memory block, inside the head the
    digest tail-cut can never reach; NOT consulted by material_change, which
    stays a digest-free skip signal."""
    from app.services import advice  # late import: advice calls back into this module

    rows, _, overall = advice.scorecard(db)
    lines = ["", "STANDING CALLS (the adviser's own open record)"]
    if overall is None:
        lines.append(
            "No standing calls yet — the record starts with the first "
            "bottom-line commitment."
        )
        return lines

    today = date.today()
    open_rows = [r for r in rows if r.status == "open"]  # already newest first
    for r in open_rows[:STANDING_OPEN_MAX]:
        origin = f"by {r.kind}" + (" (this lens)" if r.kind == kind else "")
        name = f" ({r.name})" if r.name else ""
        size = f" {r.size_hint}" if r.size_hint else ""
        # The act-by date while the follow window is open, else the judging
        # horizon — advice's own window helpers, which read only
        # created_at/horizon_date and so accept the scored pydantic rows.
        follow_end = advice._follow_end(r)
        closes = (
            f"follow window to {follow_end.isoformat()}"
            if today <= follow_end
            else f"judged to {advice._window_end(r).isoformat()}"
        )
        if advice.is_waiting(r, today):
            closes = f"WAITS for {r.waits_for.isoformat()}, not an order yet, {closes}"
        excess = (
            f" ({_signed_pct(r.excess_now_pct)} vs {overall.benchmark})"
            if r.excess_now_pct is not None and overall.benchmark
            else ""
        )
        # The investor has a resting broker order behind this call — the
        # lens must treat it as acted-on-in-motion, not as unheeded advice.
        acting = ", INVESTOR HAS A RESTING ORDER on this" if r.followed == "order" else ""
        # The investor's dispute (WP5b): unanswered, the Moves desk must
        # answer it under '## Investor disputes'; answered, the marker says
        # so, so no lens answers it twice.
        disputed = ""
        if r.disputed_at is not None:
            raised = local_date_of_utc(_naive_utc(r.disputed_at)).isoformat()
            if r.dispute_answered_at is not None:
                disputed = (
                    f", investor disputed {raised} — answered by moves "
                    f"#{r.dispute_answered_report_id}"
                )
            else:
                words = r.dispute
                if len(words) > DISPUTE_EMBED_MAX_CHARS:
                    words = words[:DISPUTE_EMBED_MAX_CHARS].rstrip() + " […]"
                disputed = f', INVESTOR DISPUTES ({raised}): "{words}"'
            # A level or zone the investor named is provenance for a
            # re-anchor (2026-09-16): show the desk the usable range,
            # answered or not — the words stay on the row, and NKE's desk
            # agreed to "the investor's mid-80s zone" with no number it was
            # allowed to write.
            price = advice.known_price(db, r.ticker) or r.price_at_call
            ranges = advice.plausible_levels(r.dispute, price) if r.dispute else []
            if ranges:
                disputed += (
                    f" [investor level {advice.levels_text(ranges)}: valid provenance — "
                    f"anchor a re-sized line 'at NN.NN' inside it]"
                )
        anchor = ""
        if r.level is not None:
            state = (
                "offered"
                if r.level_offered
                else "not offered yet"
            )
            anchor = f", anchor {r.level:,.2f} ({state})"
        lines.append(
            f"- {r.ticker}{name} — {r.action.upper()}{size}, made "
            f"{local_date_of_utc(r.created_at).isoformat()} {origin}, affirmed "
            f"×{r.times_affirmed} (last {local_date_of_utc(r.last_affirmed_at).isoformat()})"
            f"{anchor}, "
            f"price {_signed_pct(r.ret_now_pct)} since the call{excess}, {closes}{acting}"
            f"{disputed}"
        )
    if len(open_rows) > STANDING_OPEN_MAX:
        lines.append(
            f"…plus {len(open_rows) - STANDING_OPEN_MAX} more open calls, "
            "oldest omitted"
        )
    if not open_rows:
        lines.append("No calls currently open.")

    # The investor's declines, while their judging window still runs: the
    # lens is told the reason and whether anything has changed since — the
    # very check the extraction guard applies to a re-pitch (advice.
    # new_evidence_since), so the model and the tracker read one fact.
    declined = [
        r
        for r in rows
        if r.status == "declined"
        and r.declined_at is not None
        and today < advice._window_end(r)
    ]
    if declined:
        lines.append(
            "DECLINED BY THE INVESTOR (closed for re-pitching — leave each out "
            "of '## Bottom line' unless new evidence is named here, and then "
            "say what changed):"
        )
        for r in declined[:STANDING_OPEN_MAX]:
            name = f" ({r.name})" if r.name else ""
            since = local_date_of_utc(r.declined_at)
            # The stored row, not this scored one: its level is in the unit
            # of the stored bars it is compared with.
            evidence = advice.new_evidence_since(db, db.get(AdviceCall, r.id), since, today)
            state = (
                f"NEW EVIDENCE since: {evidence}"
                if evidence
                else "no new evidence since the decline"
            )
            lines.append(
                f"- {r.ticker}{name} — {r.action.upper()} declined "
                f"{since.isoformat()}: \"{r.declined_reason}\" · {state}"
            )

    hit = (
        f"hit rate {overall.hit_rate:.0f}% ({overall.hits}/{overall.scored} scored)"
        if overall.hit_rate is not None
        else "no calls scored yet"
    )
    if overall.hit_rate_excess is not None:
        # The beta-stripped verdict: direction can be right and still lose
        # to just holding the benchmark.
        hit += (
            f", vs {overall.benchmark} {overall.hit_rate_excess:.0f}% "
            f"({overall.hits_excess}/{overall.scored_excess} beat it)"
        )
    lines.append(
        f"Record: {hit} | following was worth "
        f"{_signed_pct(overall.followed_avg_aligned_pct)}/call, ignoring left "
        f"{_signed_pct(overall.ignored_avg_aligned_pct)}/call on the table "
        "(aligned: an avoided fall counts positive) | "
        f"{overall.open_calls} open, {overall.followed_calls} followed, "
        f"{overall.ignored_calls} ignored"
        + (f", {overall.lapsed_calls} lapsed" if overall.lapsed_calls else "")
        + (
            f", {overall.declined_calls} declined by the investor"
            if overall.declined_calls
            else ""
        )
        + (
            f", {overall.never_offered_calls} whose anchor level was never offered"
            if overall.never_offered_calls
            else ""
        )
    )

    resolved: list[tuple[date, str]] = []
    for r in rows:
        if r.status == "reversed" and r.reversed_at is not None:
            when, note = local_date_of_utc(r.reversed_at), "withdrawn"
            stamp = when
        elif r.status == "expired":
            when = advice._window_end(r)
            note = (
                "window closed, its anchor level never offered"
                if r.never_offered
                else "window closed"
            )
            stamp = when
        elif r.status == "lapsed" and r.lapsed_on is not None:
            # The lens itself walked away — LAPSE_SILENT_REPORTS of its own
            # reports passed without a re-pitch and no position was entered.
            when, note = r.lapsed_on, "abandoned by its lens, lapsed"
            stamp = when
        elif r.status == "superseded" and r.superseded_at is not None:
            # The lens stood the call down with a bottom-line hold.
            when, note = local_date_of_utc(r.superseded_at), "stood down by a hold"
            stamp = when
        elif r.status == "declined" and r.declined_at is not None:
            when = local_date_of_utc(r.declined_at)
            note = f"declined by the investor (\"{r.declined_reason}\")"
            stamp = when
        elif r.status == "followed":
            # No stored resolution date for a follow — the follow-window end
            # bounds how long ago the action can have happened, and for a
            # freshly followed call it still lies AHEAD of today; the recency
            # sort/filter must clamp to today while the printed date keeps
            # the real window end, phrased in the right tense.
            stamp = advice._follow_end(r)
            when = min(stamp, today)
            note = (
                "acted on, window ran to"
                if stamp <= today
                else "acted on, follow window open to"
            )
        else:
            continue
        if (today - when).days <= STANDING_RESOLVED_DAYS:
            name = f" ({r.name})" if r.name else ""
            # The judged move — the same basis the verdict uses (90-day
            # window once elapsed, else to date/cap).
            basis = r.ret_90_pct if r.ret_90_pct is not None else r.ret_now_pct
            resolved.append(
                (
                    when,
                    f"- {r.ticker}{name} — {r.action} made "
                    f"{local_date_of_utc(r.created_at).isoformat()} by {r.kind}: {note} "
                    f"{stamp.isoformat()}, judged move {_signed_pct(basis)}",
                )
            )
    if resolved:
        lines.append("Recently resolved:")
        lines += [
            text
            for _, text in sorted(resolved, key=lambda x: x[0], reverse=True)[
                :STANDING_RESOLVED_MAX
            ]
        ]
    return lines


def _review_verdict_sections(db: Session) -> list[str]:
    """The review desk's latest bottom line, embedded for the MOVES digest
    only. Since the one-sizing-voice split (audit #1) the review contract
    mints no sized calls — its bottom line is agree/dispute/watch verdicts —
    and a dispute only becomes a re-sized order if the moves desk reads it:
    lenses otherwise never see each other's reports. Data only; the
    address-every-dispute instruction lives in MOVES_SYSTEM."""
    prev = last_report(db, "review")
    bottom = _bottom_line(prev.content) if prev is not None else ""
    if not bottom:
        return []
    if len(bottom) > BRIEF_EMBED_MAX_CHARS:
        bottom = bottom[:BRIEF_EMBED_MAX_CHARS] + " […]"
    prev_date = local_date_of_utc(_naive_utc(prev.created_at)).isoformat()
    return [
        "",
        f"REVIEW DESK VERDICT ({prev_date} — the risk lens's latest bottom line)",
        bottom,
    ]


def _held(db: Session) -> list[str]:
    """Tickers with an open position, from the replayed trade log."""
    state = engine.replay(list(db.scalars(select(Transaction)).all()))
    return sorted(engine.open_positions(state))


def _held_flips_since(
    db: Session, held: list[str], since: date, today: date
) -> list[dict]:
    """Sentiment label flips on HELD names dated on or after ``since``,
    newest first. Watchlist flips are deliberately not a wake signal: they
    change no position, and with labels flipping on most sweeps they were
    re-running both lenses on every re-press (they still render in the
    digest's WHAT CHANGED lines). >= mirrors _memory_sections: snapshots
    are date-granular, so a flip on the previous report's own day should
    wake the lens, at the price of one possible re-run. When in doubt, run.
    """
    days = max((today - since).days, 0) + 1
    return [f for f in news.snapshot_flips(db, held, days=days) if f["date"] >= since]


def _reports_on(db: Session, kind: str, day: date) -> int:
    """Same-kind reports whose LOCAL day is ``day``. Stamps are naive UTC,
    so the day boundary is resolved per row (a coarse UTC floor keeps the
    scan to the last two days)."""
    floor = datetime.combine(day - timedelta(days=1), datetime.min.time())
    stamps = db.scalars(
        select(AdvisorReport.created_at).where(
            AdvisorReport.kind == kind, AdvisorReport.created_at >= floor
        )
    ).all()
    return sum(1 for s in stamps if local_date_of_utc(_naive_utc(s)) == day)


def _flip_capped(db: Session, kind: str, today: date) -> bool:
    """Whether the once-a-day flip re-run of this lens is already spent."""
    return _reports_on(db, kind, today) >= FLIP_RERUN_CAP_REPORTS


def _next_letter_due(prev_date: date) -> date:
    """First day the journal cadence fires again: a LETTER_PERIOD_MONTHS
    hop from the previous letter, walked forward past month-end clamping
    so the note names the day the gate in material_change actually opens
    (a Nov 30 letter is due Mar 1, not the clamped Feb 28)."""
    due = _months_ago(prev_date, -LETTER_PERIOD_MONTHS)
    while prev_date > _months_ago(due, LETTER_PERIOD_MONTHS):
        due += timedelta(days=1)
    return due


def _is_weekend(day: date) -> bool:
    return day.weekday() >= 5


def _trading_day_between(after: date, upto: date) -> bool:
    """Whether a weekday (Mon–Fri) lies strictly after ``after`` and no later
    than ``upto`` — the "new market day" test (2026-09-06 review E9 /
    decision D1): Saturday and Sunday bring no new session, so a weekend
    press after a Friday report has nothing new to read; Monday does."""
    d = after + timedelta(days=1)
    while d <= upto:
        if d.weekday() < 5:
            return True
        d += timedelta(days=1)
    return False


def last_trading_day(day: date) -> date:
    """The most recent weekday on or before ``day`` (no exchange calendar —
    holidays are not modelled)."""
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def next_trading_day(day: date) -> date:
    """The first weekday strictly after ``day``."""
    day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


OPEN_BOOK_MAX = 6  # calls named in the skip note's one-line open book


def open_book_line(db: Session, today: date | None = None) -> str:
    """The open book in one line — "MRK exit (2 sessions left), HON exit
    (3), MCD trim (5), CSCO buy (8)" — for the One Button's no-change
    outcome (2026-09-06 review U5: a quiet run should say what still
    stands, not write a report about it). Read from the offline lifecycle
    judgment: no network, no LLM. Empty when nothing is open."""
    from app.services import advice  # late import: advice calls back into this module

    today = today or date.today()
    rows = [
        (c, j) for c, j in advice.judged_offline(db) if j.status == "open"
    ]
    rows.sort(key=lambda cj: (cj[1].act_by or date.max, cj[0].ticker))
    bits: list[str] = []
    for c, j in rows[:OPEN_BOOK_MAX]:
        if j.act_by is None:
            bits.append(f"{c.ticker} {c.action}")
            continue
        waits = advice._waits(c)
        if waits is not None and today < waits[1]:
            bits.append(f"{c.ticker} {c.action} (waits for {waits[0].isoformat()})")
            continue
        left, d = 0, today
        while d < j.act_by:
            d += timedelta(days=1)
            if d.weekday() < 5:
                left += 1
        if j.act_by < today:
            when = "window closed"
        elif left == 0:
            when = "act today"
        else:
            when = f"{left} session{'s' if left != 1 else ''} left"
        bits.append(f"{c.ticker} {c.action} ({when})")
    if len(rows) > OPEN_BOOK_MAX:
        bits.append(f"+{len(rows) - OPEN_BOOK_MAX} more")
    return ", ".join(bits)


def skip_note(db: Session, kind: str) -> str:
    """The One Button's visible why for a lens that material_change declined
    to run — computed after the fact so the gate stays a plain reason-or-None.
    The journal names when its cadence next fires; a lens whose once-a-day
    flip re-run is spent says so (the flip is real, the cap is the reason);
    a weekend says the markets are closed; otherwise the plain anchor date.
    Review and moves append the open book in one line — the whole
    "no change" outcome the reviewer asked for (U5) — so a quiet run still
    says what stands."""
    prev = last_report(db, kind)
    if prev is None:  # unreachable in practice: no report means the lens runs
        return "Nothing material"
    prev_date = local_date_of_utc(_naive_utc(prev.created_at))
    if kind == "journal":
        return f"Quarterly letter - next due {_next_letter_due(prev_date).isoformat()}"
    today = date.today()
    if _flip_capped(db, kind, today) and _held_flips_since(db, _held(db), prev_date, today):
        note = "Sentiment flips already re-ran this lens today"
    elif _is_weekend(today) and not _trading_day_between(prev_date, today):
        note = (
            f"Weekend — markets are closed, nothing material since "
            f"{prev_date.isoformat()}"
        )
    else:
        note = f"Nothing material since {prev_date.isoformat()}"
    book = open_book_line(db, today)
    return f"{note} · open: {book}" if book else note


def material_change(db: Session, kind: str) -> str | None:
    """Run/skip signal for the One Button: a short human reason to generate
    this lens now, or None when nothing material happened since its last
    report. DB-local and deterministic — no LLM, no network — so a skip
    costs nothing. The manual per-lens endpoint never consults this: an
    explicit press always generates. ``skip_note`` words the None case for
    the orchestrator.

    A new market day is material by itself for review/moves — a day of news
    and trading always warrants a fresh look, so only SAME-DAY re-presses
    can skip (the journal stays cadence-only). The specific signals are
    checked first so a run carries the most informative reason, and they are
    what can wake a lens twice in one day: trades unconditionally, a
    sentiment flip on a HELD name at most once a day (FLIP_RERUN_CAP_REPORTS),
    watchlist adds / target crossings (moves) and a MATERIAL_MOVE_PCT
    stored-close move. Deliberately NOT signals: newly stored articles or
    briefs (every One Button press produces those, so counting them would
    mean never skipping), watchlist flips (no position changes) and live
    quotes (network).
    """
    prev = last_report(db, kind)
    if prev is None:
        return f"first {kind} report"
    prev_at = _naive_utc(prev.created_at)
    prev_date = local_date_of_utc(prev_at)  # UTC stamp -> the app's local day
    today = date.today()

    if kind == "journal":
        # Cadence-only: the journal's material is the elapsed quarter itself.
        if prev_date <= _months_ago(today, LETTER_PERIOD_MONTHS):
            return (
                "a quarter has passed since the last journal "
                f"({prev_date.isoformat()})"
            )
        return None

    # Decisions only: a recorded DIVIDEND is routine income — it belongs in
    # the WHAT CHANGED display, but it is never by itself worth two full
    # lens runs (audit #5).
    n_tx = db.scalar(
        select(func.count())
        .select_from(Transaction)
        .where(Transaction.created_at > prev_at)
        .where(Transaction.type.in_((TxType.BUY, TxType.SELL, TxType.RSU)))
    )
    if n_tx:
        return f"{n_tx} trade(s) recorded since {prev_date.isoformat()}"

    # The investor talked back (WP5b) — same rank as a trade: a dispute
    # raised since the previous Moves report and still unanswered, or a
    # note this lens has not acknowledged yet.
    if kind == "moves":
        disputed = db.scalars(
            select(AdviceCall.ticker)
            .where(
                AdviceCall.disputed_at > prev_at,
                AdviceCall.dispute_answered_at.is_(None),
            )
            .order_by(AdviceCall.disputed_at.desc())
        ).first()
        if disputed:
            return f"investor dispute on {disputed} awaiting an answer"
    pending_note = investor_notes.pending_wake(db, kind, prev_at)
    if pending_note:
        return pending_note

    held = _held(db)
    watchlist = list(db.scalars(select(WatchlistItem)).all())
    # The cap is checked first (one cheap query) so a spent lens never pays
    # for the flip scan; skip_note re-derives this to word the skip.
    if not _flip_capped(db, kind, today):
        flips = _held_flips_since(db, held, prev_date, today)
        if flips:
            f = flips[0]
            return f"sentiment flipped on {f['ticker']} ({f['from_label']} -> {f['to_label']})"

    if kind == "moves":
        n_watch = db.scalar(
            select(func.count())
            .select_from(WatchlistItem)
            .where(WatchlistItem.added_at > prev_at)
        )
        if n_watch:
            return f"{n_watch} name(s) added to the watchlist since {prev_date.isoformat()}"
        # Pool churn is deliberately NOT a wake signal: the discovery pool is
        # out of the moves digest (2026-08-06), so new/resolved candidates
        # change nothing this lens can see. A promotion wakes it anyway via
        # the watchlist-add check above.
        crossed = _target_crossings(
            watchlist, _price_moves_since(db, [w.ticker for w in watchlist], prev_date)
        )
        if crossed:
            return f"{crossed[0]} crossed its target price"

    big = [
        (t, m["pct"])
        for t, m in _price_moves_since(db, held, prev_date).items()
        if m["pct"] is not None and abs(m["pct"]) >= MATERIAL_MOVE_PCT
    ]
    if big:
        ticker, pct = max(big, key=lambda x: abs(x[1]))
        return f"{ticker} moved {pct:+.1f}% since {prev_date.isoformat()}"

    # A new MARKET day (decision D1, E9): a weekday has passed since the
    # previous report — Saturday and Sunday bring no session, so a weekend
    # press after Friday's report has nothing new to read and skips (the
    # signals above still wake a lens on any day); Monday runs.
    if _trading_day_between(prev_date, today):
        return f"a new market day since the last {kind} report ({prev_date.isoformat()})"
    return None


def build_digest(
    db: Session, kind: str = "review", news_focus: set[str] | None = None
) -> str:
    """Deterministic text snapshot of the whole portfolio for the model.

    The shared sections are always present, and every kind gets the memory
    block (previous same-kind bottom line + computed WHAT CHANGED) plus the
    STANDING CALLS record right after TOTALS. ``kind`` then appends its own
    self-contained sections:
    "moves" the holdings signals + watchlist research + discovery pool,
    "journal" the period window + the full trade log with realized outcomes.

    ``news_focus`` (audit #7, the ask surface): when given, only those
    holdings keep their full NEWS CONTEXT entry (headlines + brief) — the
    rest collapse to their one-line rollup, since a question about one name
    should not pay for every holding's narrative. An empty set falls back
    to the top NEWS_FOCUS_FALLBACK_TOP holdings by weight (portfolio-level
    questions still get real context). Reports always pass None: a stored
    report's digest is the complete picture, never a slice.

    Size-budgeted: each embedded brief is capped at BRIEF_EMBED_MAX_CHARS and
    the whole digest at DIGEST_MAX_CHARS, both with explicit truncation
    markers — what is stored is exactly what the model is sent.

    Raises ValueError when there are no transactions to analyze.
    """
    base = get_setting(db, "base_currency").strip().upper() or "USD"
    txs = list(
        db.scalars(select(Transaction).order_by(Transaction.date, Transaction.id)).all()
    )
    if not txs:
        raise ValueError("No transactions recorded — there is no portfolio to analyze.")

    holdings = engine.build_holdings(txs, base)
    summary = engine.build_summary(txs, base)
    risk = risk_service.build_risk(
        txs, base, _benchmark(db), themes=risk_service.themes_config(db)
    )
    # ticker -> the investor's theme, tagged on every holding and watchlist
    # line so a lens sees which theme a name would add to.
    theme_of = themes_service.theme_names(db)
    goal = goal_service.build_goal(db, base, include_outside=False)
    # The wealth above is the broker's alone; the deposit plan is the Goal
    # page's own. With a target date the amount depends on the wealth, so the
    # broker-only one asked for more a month than the page (2026-12-22 review).
    # The page's figures without its writes: nothing is recorded here.
    plan_goal = (
        goal_service.build_goal(db, base)
        if db.scalars(select(OtherAsset.id).limit(1)).first() is not None
        else goal
    )
    cash = cash_service.build_cash_positions(db, base)
    first_buy = _held_since(txs)
    today = date.today().isoformat()

    lines: list[str] = [
        f"PORTFOLIO DIGEST — {today}, base currency {base}",
    ]
    today_d = date.today()
    if _is_weekend(today_d):
        # Weekend plan mode (2026-09-06 review E9 / U17): a report written
        # on a Saturday or Sunday reads Friday's closes and is the plan for
        # Monday's open — say so, so no date or "today's move" is misread.
        lines.append(
            f"WEEKEND — {today_d:%A} {today}: markets are closed; the newest closes "
            f"are {last_trading_day(today_d):%A} {last_trading_day(today_d).isoformat()}'s. "
            f"This report is the plan for the next session, "
            f"{next_trading_day(today_d):%A} {next_trading_day(today_d).isoformat()}: "
            "state every order for that open and date every window from it."
        )
    lines += [
        "",
        "TOTALS",
        f"Holdings value: {_n(summary.total_value)} {base} across "
        f"{summary.holdings_count} positions | invested capital: "
        f"{_n(summary.total_cost_basis)} {base}",
        f"Unrealized P&L: {_n(summary.unrealized_pnl)} {base} "
        f"({_n(summary.unrealized_pnl_pct, '%')}) — price effect "
        f"{_n(summary.unrealized_price_pnl)}, FX effect {_n(summary.unrealized_fx_pnl)}",
        f"Realized P&L: {_n(summary.realized_pnl)} {base} | dividends received: "
        f"{_n(summary.dividends)} {base}",
        "Money-weighted return (XIRR, "
        + ("annualized" if summary.xirr_annualized else "cumulative — history under a year")
        + f"): {_n(summary.xirr_pct, '%')}"
        + (
            f" since {summary.xirr_since.isoformat()}"
            if summary.xirr_since
            else ""
        ),
    ]
    if cash.has_flows:
        per_ccy = ", ".join(
            f"{p.currency} {_n(p.balance)}" for p in cash.positions
        )
        lines.append(
            f"Cash: {_n(cash.total_base)} {base} total ({per_ccy}) | total wealth "
            f"(holdings + cash): {_n(goal.get('total_wealth'))} {base}"
        )
    else:
        lines.append("Cash: not derivable (no deposits/withdrawals recorded)")
    lines += _fx_rate_lines(db, holdings, cash, base)
    if summary.unpriced_tickers:
        lines.append(
            "No live price for: " + ", ".join(summary.unpriced_tickers)
            + " — excluded from value figures above"
        )

    # The client's stated mandate leads everything the lenses read — the
    # shared rules make them size within it and flag breaches. Absent when
    # unset: the adviser must not hallucinate a tolerance that was never
    # stated (audit #2).
    policy = get_setting(db, "investor_policy").strip()
    if policy:
        if len(policy) > POLICY_EMBED_MAX_CHARS:
            policy = policy[:POLICY_EMBED_MAX_CHARS].rstrip() + " […]"
        lines += ["", "INVESTOR POLICY (the client's standing mandate, stated in Settings)", policy]
    # The investor's dated notes (WP5b), right under the mandate — each
    # listed to a lens until that lens acknowledged it, standing ones
    # every time; absent when none is pending.
    lines += investor_notes.digest_lines(db, kind)
    # The free-trade counter, right under the mandate that names the
    # allowance — absent when no budget is set (same idiom as the policy).
    lines += trade_slots.digest_lines(db)
    # The deposit plan (WP6, M7): what the next deposit is and how far the
    # book runs behind it — the desk says what it buys first.
    lines += _new_cash_lines(plan_goal, base)

    lines += _memory_sections(db, kind, txs, holdings, summary, base)
    lines += _standing_calls_sections(db, kind)  # same tail-cut-safe zone
    if kind == "moves":
        lines += _review_verdict_sections(db)  # ditto — disputes must survive
        lines += _recent_decisions_sections(txs)  # ditto — executions must survive
    if kind in CONDUCT_KINDS:
        # The journal's conduct audit as live checks (WP6, U13): the sizing
        # desk sizes around a flagged habit, the journal starts from them.
        lines += conduct.digest_lines(conduct.build(db, base, holdings=holdings))

    core = core_holdings(db)
    # Known report dates from the Alpha Vantage cache. Cache READ only —
    # every AV spend lives in the background maintenance loop, so report
    # generation (and the One Button) can never touch the AV budget.
    edates = earnings.next_earnings(db, [h.ticker for h in holdings])
    lines += [
        "",
        "HOLDINGS (by weight; price/cost in the ticker's currency"
        + ("; CORE HOLD = long-term position out of advice scope" if core else "")
        + ")",
    ]
    for h in holdings:
        since = first_buy.get(h.ticker)
        lines.append(
            f"- {h.ticker} ({h.name or 'unknown'}) | {h.sector or 'Other'} | "
            f"{_theme_bit(theme_of, h.ticker)}"
            f"weight {_n(h.weight_pct, '%', 1)} | {_n(h.quantity, '', 4)} @ avg "
            f"{_n(h.avg_cost)} {h.currency}, last {_n(h.last_price)}"
            f"{_session_note(h.session, h.last_close)} | value "
            f"{_n(h.market_value)} {base} | unrealized "
            f"{_n(h.unrealized_pnl_pct, '%', 1)} (price {_n(h.price_pnl)}, "
            f"FX {_n(h.fx_pnl)}) | first bought {since.isoformat() if since else 'n/a'}"
            f"{_earnings_bit(edates, h.ticker)}"
            + (" | CORE HOLD" if h.ticker in core else "")
        )

    m = risk["metrics"]
    lines += [
        "",
        "PERFORMANCE & RISK (computed over the available history; "
        f"{m['sample_days']} trading days, benchmark {m['benchmark']}, "
        f"risk-free {_n(m['risk_free_rate_pct'], '%', 1)})",
        f"Period TWR: {_n(m['period_return_pct'], '%')} | annualized return: "
        f"{_n(m['annualized_return_pct'], '%')} | annualized volatility: "
        f"{_n(m['annualized_volatility_pct'], '%')} | Sharpe: {_n(m['sharpe'])}",
        f"Max drawdown: {_n(m['max_drawdown_pct'], '%')} | beta vs benchmark: "
        f"{_n(m['beta'])} | correlation: {_n(m['correlation'])} | best/worst day: "
        f"{_n(m['best_day_pct'], '%')} / {_n(m['worst_day_pct'], '%')}",
        f"Concentration: HHI {_n(risk['hhi'], '', 4)} -> "
        f"{_n(risk['effective_positions'], '', 1)} effective positions",
        "Sector exposure: "
        + (
            ", ".join(f"{s['label']} {_n(s['pct'], '%', 1)}" for s in risk["sectors"])
            or "n/a"
        ),
        "Currency exposure: "
        + (
            ", ".join(f"{c['label']} {_n(c['pct'], '%', 1)}" for c in risk["currencies"])
            or "n/a"
        ),
    ]
    # The investor's named cross-sector themes, computed — one number per
    # theme that every consumer shares, instead of each lens re-deriving it
    # narratively.
    for th in risk.get("themes") or []:
        line = f"Theme exposure — {th['name']}: {_n(th['pct'], '%', 1)}"
        if th["cap_pct"] is not None:
            line += f" (investor's cap {_n(th['cap_pct'], '%', 0)}"
            line += " — ABOVE CAP)" if th["pct"] > th["cap_pct"] else ")"
        line += f" | members held: {', '.join(th['tickers']) or 'none'}"
        # A held member with no live quote is excluded from the sum — say
        # so, or on a vendor-outage day the pct reads as the whole story.
        if th.get("unpriced"):
            line += (
                " | held but unpriced, excluded from the sum: "
                f"{', '.join(th['unpriced'])}"
            )
        if th.get("unmatched"):
            line += (
                " | listed members matching nothing held or watchlisted "
                f"(dead entries?): {', '.join(th['unmatched'])}"
            )
        lines.append(line)
    # The other side of the split: a newcomer that belongs to a theme but
    # was never given one is exactly what the review desk should catch —
    # hand it the data.
    if risk.get("themes") and risk.get("unthemed"):
        lines.append(
            f"Holdings in no theme ({_n(risk['unthemed_pct'], '%', 1)}): "
            f"{', '.join(risk['unthemed'])}"
        )
    for f in risk["flags"]:
        lines.append(f"Flag ({f['level']}): {f['text']}")

    cfg = goal["config"]
    flows = goal["cash_flows"]
    lines += [
        "",
        "GOAL (financial-independence target on total wealth)",
        f"Target: {_n(cfg['target_amount'])} {base} | progress: "
        f"{_n(goal['progress_pct'], '%')} | P&L vs net deposits: "
        f"{_n(goal['invested_pnl'])} {base}",
        f"Deposits: {_n(flows['deposited'])} in / {_n(flows['withdrawn'])} out over "
        f"{flows['months_active'] or 'n/a'} completed months | avg monthly net: "
        f"{_n(flows['avg_monthly_net'])} | assumed contribution: "
        f"{_n(plan_goal['assumed_monthly_contribution'])}/mo | expected return: "
        f"{_n(cfg['expected_return_pct'], '%', 1)}",
    ]
    eta = goal.get("eta") or {}
    if goal.get("reached"):
        lines.append("Projected ETA: reached — total wealth is at or above the target")
    elif eta:
        lines.append(
            "Projected ETA: "
            + ", ".join(
                f"{name} {e['years']}y ({e['date']})" if e.get("months") else f"{name} n/a"
                for name, e in eta.items()
            )
        )

    # The moves digest replaces this raw dump with its head-zone RECENT
    # DECISIONS block (7 days, decisions-only, an acknowledge mandate): the
    # 2026-08-12 CAT trim sat as the 20th line of this section and the
    # sizing lens re-pitched the trim as untouched — data without salience.
    # Same stance as the WATCHLIST skip below.
    if kind != "moves":
        lines += ["", f"RECENT ACTIVITY (last {DIGEST_RECENT_TX} transactions)"]
        for t in txs[-DIGEST_RECENT_TX:]:
            lines.append(_tx_line(t))

    # Resting broker orders — absent entirely when none (the INVESTOR
    # POLICY idiom: never hand the model an empty section to riff on).
    lines += orders_service.digest_lines(db)

    # The moves digest skips this shared block: its WATCHLIST RESEARCH pack
    # is a strict superset (same quote/target/note plus technicals, sentiment
    # and briefs), so rendering both repeated every fact — two renderings of
    # one fact can disagree — and paid a second quote fetch (audit #8).
    if kind != "moves":
        watchlist = list(db.scalars(select(WatchlistItem)).all())
        held = {h.ticker for h in holdings}
        both = any(w.ticker in held for w in watchlist)
        lines += [
            "",
            "WATCHLIST (researched names; HELD = also in HOLDINGS above)"
            if both
            else "WATCHLIST (researched but not held)",
        ]
        if watchlist:
            quotes = market_data.get_quotes([w.ticker for w in watchlist])
            for w in watchlist:
                # quote_state normalizes GBp pence -> GBP so the price and
                # distance-to-target match every other consumer and the
                # buy-side pack; the raw quote would read ~100x high for LSE
                # tickers.
                ccy, price, _ = quote_state(w.ticker, quotes.get(w.ticker) or {})
                last_close, session = close_state(w.ticker, quotes.get(w.ticker) or {})
                dist = ""
                dist_pct = pct_to_level(w.target_price, price)
                if dist_pct is not None:
                    dist = f" ({_n(dist_pct, '%', 1)} to target)"
                note = f" | note: {w.notes}" if w.notes else ""
                zone = watchlist_zones.digest_bit(
                    price, w.zone_low, w.zone_high, w.invalidation,
                    w.next_event, w.next_event_date,
                )
                theme = f" | theme: {theme_of[w.ticker]}" if w.ticker in theme_of else ""
                lines.append(
                    f"- {w.ticker}: last {_n(price)} {ccy}"
                    f"{_session_note(session, last_close)}, "
                    f"target {_n(w.target_price)}{dist}"
                    f"{' | HELD' if w.ticker in held else ''}{zone}{theme}{note}"
                )
        else:
            lines.append("- empty")

    if news_focus is not None and not news_focus:
        news_focus = {h.ticker for h in holdings[:NEWS_FOCUS_FALLBACK_TOP]}
    lines += [
        "",
        "NEWS CONTEXT (stored locally per holding; absence means none fetched"
        + (
            "; full detail only for the names this question concerns, "
            "one-line rollups otherwise"
            if news_focus is not None
            else ""
        )
        + ")",
    ]
    for h in holdings:
        articles = news.list_articles(db, h.ticker)
        if not articles:
            lines.append(f"- {h.ticker}: no stored news")
            continue
        rollup = news.sentiment_summary(articles)
        rollup_txt = f"rollup {_rollup_line(rollup)}" if rollup else "none analyzed yet"
        lines.append(f"- {h.ticker}: {len(articles)} stored articles, {rollup_txt}")
        if news_focus is not None and h.ticker not in news_focus:
            continue  # collapsed: the rollup line carries the label (audit #7)
        lines += _headline_lines(articles, 5)
        briefs = news.list_briefs(db, h.ticker)
        if briefs:
            lines += _brief_lines(h.ticker, briefs[0])

    if kind == "moves":
        lines += _rotate_sections(db, holdings)  # the sell side — funds first
        lines += _scout_sections(db)  # the buy side: watchlist research
        # Macro context only — the discovery pool stays OUT of this digest.
        # Candidates reach the moves desk exclusively through the investor's
        # own promote (they then appear as watchlist rows); the lens must
        # never see, endorse or rank an unpromoted name (2026-08-06).
        lines += ["", *discovery.market_narrative(db)]
    elif kind == "journal":
        lines += _letter_sections(db, txs, base, summary, holdings)
        lines += _audit_sections(txs, base)  # the conduct evidence

    digest = "\n".join(lines)
    trimmed_briefs = digest.count(BRIEF_TRUNCATED_MARKER)
    total = len(digest)
    if total > DIGEST_MAX_CHARS:
        digest = digest[:DIGEST_MAX_CHARS].rstrip() + (
            f"\n\n[DIGEST TRUNCATED — the full digest ran {total:,} characters, "
            f"over the {DIGEST_MAX_CHARS:,}-character budget; sections after "
            "this point were cut. Prune the watchlist or stored briefs to fit.]"
        )
        log.warning(
            "digest (kind=%s) hit the size budget: %d chars cut to %d",
            kind,
            total,
            DIGEST_MAX_CHARS,
        )
    if trimmed_briefs:
        log.info(
            "digest (kind=%s): %d embedded brief(s) cut to %d chars each",
            kind,
            trimmed_briefs,
            BRIEF_EMBED_MAX_CHARS,
        )
    log.debug("digest (kind=%s) final size: %d chars", kind, len(digest))
    return digest


def _scout_sections(db: Session) -> list[str]:
    """Watchlist research pack: everything the news sweeps and the technicals
    engine hold about each watched name — the buy-side evidence the moves
    lens ranks. All stored/derived data; no new gathering happens here."""
    watchlist = list(
        db.scalars(select(WatchlistItem).order_by(WatchlistItem.ticker)).all()
    )
    lines = ["", "WATCHLIST RESEARCH (the buy-side names to rank; all data as stored)"]
    if not watchlist:
        lines.append("- watchlist is empty — nothing to scout")
        return lines
    quotes = market_data.get_quotes([w.ticker for w in watchlist])
    material = news.material(db, [w.ticker for w in watchlist])
    edates = earnings.next_earnings(db, [w.ticker for w in watchlist])
    # The investor's theme per name: a buy adds to that theme's share, which
    # the PERFORMANCE & RISK block measures against its cap.
    theme_of = themes_service.theme_names(db)
    for w in watchlist:
        ccy, price, _ = quote_state(w.ticker, quotes.get(w.ticker) or {})
        last_close, session = close_state(w.ticker, quotes.get(w.ticker) or {})
        target = ""
        if w.target_price:
            dist_pct = pct_to_level(w.target_price, price)
            dist = f" ({_n(dist_pct, '%', 1)} to target)" if dist_pct is not None else ""
            target = f" | target {_n(w.target_price)}{dist}"
        theme = f" | theme: {theme_of[w.ticker]}" if w.ticker in theme_of else ""
        note = f"{theme} | note: {w.notes}" if w.notes else theme
        # The stored entry discipline (zone / invalidation / next event)
        # rides beside the target so the lens sizes against numbers, not
        # against the cut-off machine notes (2026-09-06 review, U12).
        zone = watchlist_zones.digest_bit(
            price, w.zone_low, w.zone_high, w.invalidation, w.next_event, w.next_event_date
        )
        lines += [
            "",
            f"- {w.ticker}: last {_n(price)} {ccy}"
            f"{_session_note(session, last_close)}{target}{zone}{note}"
            f"{_earnings_bit(edates, w.ticker)}",
        ]

        sig = technicals.quick_signals(w.ticker)
        lines.append(
            f"  technicals: trend {sig['trend'] or 'n/a'}, RSI(14) "
            f"{_n(sig['rsi14'], '', 1)}, {_n(sig['vs_sma200_pct'], '%', 1)} vs 200-day"
            f"{_sr_bit(sig, w.ticker)}"
        )

        articles = news.list_articles(db, w.ticker)
        m = material[w.ticker]
        if m["rollup"]:
            flip = ""
            if m["flipped"]:
                flip = (
                    f" — FLIPPED from {m['prev_label']} "
                    f"(as of {m['prev_date'].isoformat()})"
                )
            lines.append(f"  sentiment: {_rollup_line(m['rollup'])}{flip}")
        else:
            lines.append("  sentiment: none analyzed yet")
        lines += _headline_lines(articles, 5)

        briefs = news.list_briefs(db, w.ticker)
        if briefs:
            lines += _brief_lines(w.ticker, briefs[0])
        else:
            lines.append("  No deep-dive brief stored yet.")
    return lines


def _rotate_sections(db: Session, holdings: list) -> list[str]:
    """Sell-side signal pack: the per-holding evidence the moves lens ranks
    for reductions — momentum posture plus the one sentiment fact the shared
    NEWS CONTEXT rollup does not flag: a FLIP. The rollup numbers themselves
    live in NEWS CONTEXT and are not repeated here (audit #8 — two
    renderings of one fact can drift). Full weight, cost and unrealized
    detail already sits in the shared HOLDINGS section, so only the
    decision-relevant weight/unrealized anchor is echoed. All stored/derived
    data; no new gathering happens."""
    lines = [
        "",
        "HOLDINGS SIGNALS (per position held; the sell-side evidence to rank; "
        "all data as stored)",
    ]
    if not holdings:
        lines.append("- no holdings — nothing to rotate")
        return lines
    material = news.material(db, [h.ticker for h in holdings])
    edates = earnings.next_earnings(db, [h.ticker for h in holdings])
    for h in holdings:
        lines += [
            "",
            f"- {h.ticker}: weight {_n(h.weight_pct, '%', 1)} | unrealized "
            f"{_n(h.unrealized_pnl_pct, '%', 1)}"
            f"{_earnings_bit(edates, h.ticker)}",
        ]
        sig = technicals.quick_signals(h.ticker)
        lines.append(
            f"  technicals: trend {sig['trend'] or 'n/a'}, RSI(14) "
            f"{_n(sig['rsi14'], '', 1)}, {_n(sig['vs_sma200_pct'], '%', 1)} vs 200-day"
            f"{_sr_bit(sig, h.ticker)}"
        )
        m = material[h.ticker]
        if m["rollup"] and m["flipped"]:
            lines.append(
                f"  sentiment: FLIPPED from {m['prev_label']} "
                f"(as of {m['prev_date'].isoformat()}) — current rollup in "
                "NEWS CONTEXT"
            )
    return lines


def _audit_sections(txs: list[Transaction], base: str) -> list[str]:
    """Full trade log + per-ticker realized outcomes — the behavioral
    evidence the journal's conduct audit critiques (the shared digest only
    shows a recent slice). Realized P&L and fees are converted to base for
    comparability."""
    state = engine.replay(txs)
    open_pos = engine.open_positions(state)
    buys: dict[str, int] = {}
    sells: dict[str, int] = {}
    fees: dict[str, float] = {}
    for t in txs:
        fees[t.ticker] = fees.get(t.ticker, 0.0) + (t.fees or 0.0)
        if t.type == TxType.BUY:
            buys[t.ticker] = buys.get(t.ticker, 0) + 1
        elif t.type == TxType.SELL:
            sells[t.ticker] = sells.get(t.ticker, 0) + 1

    lines = [
        "",
        f"FULL TRADE LOG (every transaction, oldest first — {len(txs)} rows; "
        "the complete history, not the recent slice above)",
    ]
    lines += [_tx_line(t) for t in txs]

    realized = state.realized_by_ticker
    lines += [
        "",
        "REALIZED OUTCOMES (per ticker ever sold; P&L in base, sign = "
        "gain/loss booked on the sells — disposition evidence)",
    ]
    if realized:
        for ticker in sorted(realized, key=lambda t: _to_base(t, realized[t], base)):
            pnl = _to_base(ticker, realized[ticker], base)
            status = "still holding part of it" if ticker in open_pos else "fully exited"
            lines.append(
                f"- {ticker}: realized {_n(pnl)} {base} from {sells.get(ticker, 0)} "
                f"sell(s) after {buys.get(ticker, 0)} buy(s) — {status}"
            )
    else:
        lines.append("- nothing sold yet; no realized gains or losses to critique")

    total_fees = sum(_to_base(t, f, base) for t, f in fees.items())
    lines.append(f"Total fees paid across the whole history: {_n(total_fees)} {base}")
    return lines


def _window_twr(txs: list[Transaction], base: str, start: date, benchmark: str):
    """(portfolio %, benchmark %) time-weighted return over [start, now],
    deposits stripped. (None, None) when price history is too thin (e.g. no
    market data) — the letter degrades gracefully then."""
    res = engine.twr_series(txs, benchmark, base)
    if res is None or res.twr.empty:
        return None, None
    ts = pd.Timestamp(start)

    def window_pct(series) -> float | None:
        if series is None or series.empty:
            return None
        v0 = series.asof(ts)
        if pd.isna(v0):  # window opens before the first priced day
            v0 = series.iloc[0]
        v1 = series.iloc[-1]
        return (v1 / v0 - 1) * 100 if v0 else None

    return window_pct(res.twr), window_pct(res.bench)


def _letter_sections(
    db: Session, txs: list[Transaction], base: str, summary, holdings: list
) -> list[str]:
    """Period-window sections for the journal: performance, value then->now,
    the decisions made in the window and news that broke in it. (The previous
    journal's bottom line rides in the shared memory block, so it is not
    repeated here.)"""
    today = date.today()
    start = _months_ago(today, LETTER_PERIOD_MONTHS)
    lines = [
        "",
        f"PERIOD COVERED: {start.isoformat()} -> {today.isoformat()} "
        f"(~{LETTER_PERIOD_MONTHS} months / one quarter)",
        "Performance this period (time-weighted, deposits/withdrawals stripped):",
    ]
    port_pct, bench_pct = _window_twr(txs, base, start, _benchmark(db))
    if port_pct is not None:
        bench_txt = f" vs benchmark {_n(bench_pct, '%')}" if bench_pct is not None else ""
        lines.append(f"- Portfolio TWR over the window: {_n(port_pct, '%')}{bench_txt}")
    else:
        lines.append(
            "- not enough price history in the window to compute a "
            "time-weighted return (see the full-history figures above)"
        )

    # Holdings value then -> now from the daily snapshot trail (same base only).
    snaps = list(
        db.scalars(
            select(Snapshot)
            .where(Snapshot.currency == base)
            .order_by(Snapshot.date)
        ).all()
    )
    in_window = [s for s in snaps if s.date >= start]
    if in_window:
        start_snap, proxy = in_window[0], ""
    elif snaps:
        start_snap = snaps[-1]
        proxy = " (no snapshot inside the window; latest available before it)"
    else:
        start_snap = None
        proxy = ""
    now_value = summary.total_value
    if start_snap is not None and start_snap.total_value:
        chg = f" ({_n((now_value / start_snap.total_value - 1) * 100, '%')})"
        lines.append(
            f"- Holdings value {_n(start_snap.total_value)} -> {_n(now_value)} {base}"
            f"{chg}, start snapshot {start_snap.date.isoformat()}{proxy}"
        )
    else:
        lines.append(
            f"- Holdings value now {_n(now_value)} {base}; no snapshot history "
            "yet to anchor the start-of-period value"
        )

    # Only deposits and withdrawals are external cash; interest and rewards
    # are income and an exchange moves money between currencies (E7, E8).
    all_window_flows = list(
        db.scalars(select(CashFlow).where(CashFlow.date >= start)).all()
    )
    window_flows = [f for f in all_window_flows if is_outside_money(f)]
    income = [f for f in all_window_flows if f.kind in ("interest", "reward")]
    if income:
        earned = sum(
            f.amount * (fx.get_rate(fx.normalize(f.currency, None)[0], base) or 1.0)
            for f in income
        )
    if window_flows:
        net = sum(
            (f.amount * (fx.get_rate(fx.normalize(f.currency, None)[0], base) or 1.0))
            for f in window_flows
        )
        lines.append(
            f"- Net external cash this period: {_n(net)} {base} across "
            f"{len(window_flows)} flow(s) — value change is market + flows, weigh both"
        )
    else:
        lines.append("- No external deposits or withdrawals recorded this period")
    if income:
        lines.append(
            f"- Interest and rewards this period: {_n(earned)} {base} (income, "
            "not money put in)"
        )

    window_txs = [t for t in txs if t.date >= start]
    lines += ["", "DECISIONS THIS PERIOD (trades dated in the window)"]
    if window_txs:
        lines += [_tx_line(t) for t in window_txs]
    else:
        lines.append("- No trades this period — the portfolio was left untouched")

    lines += [
        "",
        "NEWS DEVELOPMENTS THIS PERIOD (articles stored / briefs written in the "
        "window; full text is in the news context above)",
    ]
    any_news = False
    for h in holdings:
        recent = [
            a
            for a in news.list_articles(db, h.ticker)
            if a.fetched_at and local_date_of_utc(a.fetched_at) >= start
        ]
        briefs = [
            b for b in news.list_briefs(db, h.ticker) if local_date_of_utc(b.created_at) >= start
        ]
        if not recent and not briefs:
            continue
        any_news = True
        rollup = news.sentiment_summary(recent)
        rollup_txt = f", rollup {rollup['label']} (avg {_n(rollup['avg_score'])})" if rollup else ""
        lines.append(f"- {h.ticker}: {len(recent)} new article(s){rollup_txt}")
        lines += _headline_lines(recent, 3)
        if briefs:
            b = briefs[0]
            lines.append(
                f"    deep-dive brief written {local_date_of_utc(b.created_at).isoformat()} "
                f"({b.article_count} articles)"
            )
    if not any_news:
        lines.append("- No news stored for your holdings during this period")
    return lines


def list_reports(db: Session) -> list[AdvisorReport]:
    """Stored reports (all kinds), newest first. Full history is kept — the
    journal is the whole point — and pruned only by an explicit delete."""
    return list(
        db.scalars(select(AdvisorReport).order_by(AdvisorReport.id.desc())).all()
    )


def get_report(db: Session, report_id: int) -> AdvisorReport | None:
    """One stored report by id (with its full digest), or None."""
    return db.get(AdvisorReport, report_id)


# The compact per-report header the UI shows in the list view, parsed from the
# digest's TOTALS block. Mirrors the regexes Advisor.tsx used to run client-side
# before the list endpoint stopped shipping full digests (100k+ chars each).
_CTX_HEAD = re.compile(
    r"PORTFOLIO DIGEST\s*[—-]\s*([^,]+),\s*base currency\s+(\w+)", re.I
)
_CTX_VALUE = re.compile(
    r"Holdings value:\s*([\d.,\-]+)\s*(\w+)\s*across\s*(\d+)\s*position", re.I
)
_CTX_PNL = re.compile(r"Unrealized P&L:[^(]*\(([^)]+)\)", re.I)
_CTX_UNPRICED = re.compile(r"No live price for:\s*(.+?)\s*[—-]\s", re.I)


def _digest_holdings_value(digest: str, base: str) -> float | None:
    """The 'Holdings value:' a stored digest's TOTALS line recorded, when it
    parses, is positive and is in ``base``; None otherwise. The memory
    block's then-value (see _memory_sections). None too when that digest
    had holdings without a live price: its value left them out, and the
    snapshot (written only when every holding is priced) compares better."""
    head = digest[:4000]
    m = _CTX_VALUE.search(head)
    if m is None or m.group(2).upper() != base.upper() or _CTX_UNPRICED.search(head):
        return None
    try:
        value = float(m.group(1).replace(",", ""))
    except ValueError:
        return None
    return value if value > 0 else None


def digest_context(digest: str) -> dict[str, str | None]:
    """The tiny portfolio-snapshot summary for a stored report's list row.

    Only the digest head is scanned — every source line sits in the leading
    TOTALS block by construction (build_digest), and historical digests keep
    the same header shape."""
    head = digest[:4000]
    as_of = _CTX_HEAD.search(head)
    value = _CTX_VALUE.search(head)
    snapshot = None
    if value:
        amount, base, count = value.groups()
        snapshot = f"{amount} {base} · {count} position" + ("" if count == "1" else "s")
        pnl = _CTX_PNL.search(head)
        if pnl:
            snapshot += f" · unrealized {pnl.group(1).strip()}"
    unpriced = _CTX_UNPRICED.search(head)
    return {
        "digest_as_of": as_of.group(1).strip() if as_of else None,
        "digest_snapshot": snapshot,
        "digest_unpriced": unpriced.group(1).strip() if unpriced else None,
    }


def delete_report(db: Session, report_id: int) -> bool:
    """Delete one stored report along with its scorecard effects: the calls
    it originated (no FK cascade here) AND the stand-down/reversal stamps it
    put on other reports' calls — a rejected report must not keep retiring
    standing calls from beyond the grave. The investor's notes it carried
    are owed to its lens again. Returns False when it doesn't exist."""
    report = db.get(AdvisorReport, report_id)
    if report is None:
        return False
    from app.services import advice  # late import, mirrors generate()

    advice.delete_for_report(db, report_id)
    advice.revert_stamps_for_report(db, report)
    investor_notes.forget_report(db, report)
    db.delete(report)
    db.commit()
    return True


def generate(db: Session, kind: str) -> AdvisorReport:
    """Run one analysis of the given kind and store the report.

    Raises ValueError for an unknown kind or an empty portfolio,
    ProviderError when the integration is off/unconfigured, the call fails,
    or the model returns an empty answer (nothing is stored then).
    """
    system = KINDS.get(kind)
    if system is None:
        raise ValueError(f"Unknown analysis kind '{kind}' — expected one of {sorted(KINDS)}.")
    llm_providers.require_llm(db)  # gate up front with the friendly error
    model, think = llm_catalog.model_config(db, "advisor")

    # The report is dated by what it read, not by when the model finished: a
    # trade, note, dispute or decline recorded during those minutes is newer
    # than the report, so the next one lists it and wakes on it (2026-12-22
    # review: it read "Trades recorded since: none").
    read_at = datetime.now(timezone.utc)
    # The notes this digest is about to carry, captured before the build so
    # the acknowledgement below stamps exactly what the model read.
    carried_notes = investor_notes.carried(db, kind)
    digest = build_digest(db, kind)
    # One retry on an empty answer. Nothing is stored on failure, so a second
    # attempt is always safe — but it is NOT identical: the diagnosed prod
    # failure is the reasoning trace eating the entire shared token budget
    # before any answer (the letter lens chronically rides that edge at high
    # think levels), and an identical call dies on the same wall. The retry
    # dials thinking down so an answer fits; a genuine one-off flake is
    # re-rolled all the same.
    content = ""
    for attempt in (1, 2):
        answer = llm_providers.chat(
            db,
            model,
            system,
            digest,
            max_tokens=ADVISOR_MAX_TOKENS,
            think=think,
            timeout=ADVISOR_TIMEOUT_SECONDS,
        )
        content = news.strip_think(answer).strip()
        if content:
            break
        log.warning(
            "advisor %s: empty answer from %s (attempt %d/2)", kind, model, attempt
        )
        if isinstance(think, str):
            think = "low"
        elif think:
            think = False
    if not content:
        raise llm_providers.ProviderError(
            "The model returned an empty report twice in a row — try again."
        )

    report = AdvisorReport(
        kind=kind,
        created_at=read_at,
        model=model,
        digest=digest,
        content=content,
    )
    db.add(report)
    db.commit()
    db.refresh(report)

    # The investor's notes are acknowledged by the first report whose digest
    # carried them (WP5b) — stamped now that the report exists; a failure
    # here must never read as a failed generation.
    try:
        investor_notes.acknowledge(db, carried_notes, report)
    except Exception:
        log.exception("investor-note acknowledgement failed after report #%s", report.id)

    # Scorecard extraction (revived 2026-07-29, bottom-line commitments
    # only) rides the same gate hold and must never fail the generation:
    # the report is already stored, so any failure just leaves it
    # unstamped for the backfill to pick up later.
    try:
        from app.services import advice  # late import: advice calls back into this module

        advice.extract_in_order(db, report)
    except Exception:
        log.exception("scorecard extraction failed for report #%s", report.id)
    # The open record may have changed (new anchors, stand-downs, folds
    # moving act-by dates) — bring the anchor-level alerts in line. Its own
    # try: an alert-book hiccup must not read as an extraction failure.
    try:
        advice.sync_level_alerts(db)
    except Exception:
        log.exception("anchor-level alert sync failed after report #%s", report.id)
    return report
