"""Claude as the app's AI: the Claude Code CLI client (claude_cli), the free
news feeds (news_sources), the model picks in llm_catalog / Settings, and the
sweep's usage guard. No test starts the real CLI or touches the network:
subprocess.run and httpx.get are stubbed."""
import json
import subprocess
from datetime import datetime, timezone

import httpx
import pytest
from fastapi import HTTPException

from app.models import Setting
from app.routers.settings import SettingsUpdate, read_settings, update_settings
from app.services import claude_cli, llm_catalog, llm_providers, news, news_sources, news_sweep


@pytest.fixture(autouse=True)
def _fresh_cli_state(monkeypatch):
    monkeypatch.setattr(claude_cli, "_usage_cache", None)
    monkeypatch.setattr(claude_cli, "_status_cache", None)
    monkeypatch.setattr(
        claude_cli, "_meter", {"date": None, "calls": 0, "cost_usd": 0.0, "by_model": {}}
    )
    monkeypatch.setattr(claude_cli, "binary", lambda: "/usr/bin/claude")


def _result(**fields) -> str:
    """CLI stdout: this version prints every message, the result last."""
    base = {
        "type": "result", "subtype": "success", "is_error": False, "result": "",
        "total_cost_usd": 0.01,
        "modelUsage": {"claude-haiku-5-5": {"inputTokens": 10, "outputTokens": 5,
                                            "thinkingTokens": 3}},
    }
    base.update(fields)
    return json.dumps([{"type": "system", "subtype": "init"}, base])


@pytest.fixture
def cli(monkeypatch):
    """Stub subprocess.run; `calls` records (cmd, kwargs), `out` is the next
    stdout (or an exception to raise)."""
    state = {"calls": [], "out": _result(result="hello")}

    def fake_run(cmd, **kwargs):
        state["calls"].append((cmd, kwargs))
        if isinstance(state["out"], BaseException):
            raise state["out"]
        return subprocess.CompletedProcess(cmd, 0, stdout=state["out"], stderr="")

    monkeypatch.setattr(claude_cli.subprocess, "run", fake_run)
    return state


# ---------- the CLI client ----------


def test_chat_runs_the_cli_headless_with_no_tools_and_no_api_key(cli, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("CLAUDECODE", "1")
    out = claude_cli.chat("claude-haiku-5-5", "SYSTEM", "the digest", think="max", max_tokens=600)
    cmd, kwargs = cli["calls"][0]
    assert out.content == "hello" and out.done_reason == "stop"
    assert cmd[:2] == ["/usr/bin/claude", "-p"]
    for flag in ("--safe-mode", "--no-session-persistence"):
        assert flag in cmd
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-5-5"
    assert cmd[cmd.index("--system-prompt") + 1] == "SYSTEM"
    assert cmd[cmd.index("--effort") + 1] == "max"
    assert "--json-schema" not in cmd
    assert kwargs["input"] == "the digest"  # the prompt travels on stdin
    env = kwargs["env"]
    assert "ANTHROPIC_API_KEY" not in env and "CLAUDECODE" not in env
    assert env["DISABLE_PROMPT_CACHING"] == "1"
    # The output cap never drops below the floor (thinking counts as output).
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == str(claude_cli.MIN_OUTPUT_TOKENS)


def test_schema_call_returns_the_validated_object_as_json(cli):
    cli["out"] = _result(result="ignored", structured_output={"sentiment": "bullish", "score": 0.5})
    schema = {"type": "object"}
    out = claude_cli.chat("claude-haiku-5-5", "s", "u", schema=schema)
    cmd = cli["calls"][0][0]
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == schema
    assert json.loads(out.content) == {"sentiment": "bullish", "score": 0.5}


@pytest.mark.parametrize(
    "think, effort",
    [(None, None), (True, "high"), (False, "low"), ("off", "low"), ("medium", "medium"),
     ("bogus", claude_cli.DEFAULT_EFFORT)],
)
def test_effort_mapping(think, effort):
    assert claude_cli.effort_for(think) == effort


def test_chat_meters_calls_and_cost(cli):
    claude_cli.chat("claude-haiku-5-5", "s", "u")
    claude_cli.chat("claude-haiku-5-5", "s", "u")
    m = claude_cli.meter()
    assert m["calls"] == 2 and m["cost_usd"] == pytest.approx(0.02)
    assert m["by_model"] == {"claude-haiku-5-5": 2}


def test_plan_limit_is_a_rate_limit_with_a_wait_until_reset(cli):
    cli["out"] = _result(is_error=True, api_error_status=429,
                         result="You've hit your limit · resets 5pm (Europe/Paris)")
    with pytest.raises(llm_providers.RateLimitError) as err:
        claude_cli.chat("claude-sonnet-5-6", "s", "u")
    assert err.value.retry_after >= 60


def test_signed_out_cli_says_how_to_sign_in(cli):
    cli["out"] = _result(is_error=True, result="Not logged in · Please run /login")
    with pytest.raises(llm_providers.ProviderError, match="isn't signed in"):
        claude_cli.chat("claude-sonnet-5-6", "s", "u")


def test_answer_past_the_output_cap_is_a_truncated_empty_result(cli):
    cli["out"] = _result(is_error=True, result=(
        "API Error: Claude's response exceeded the 16000 output token maximum."))
    out = claude_cli.chat("claude-sonnet-5-6", "s", "u")
    assert out.content == "" and out.truncated


def test_server_error_and_timeout_are_transport_errors(cli):
    cli["out"] = _result(is_error=True, api_error_status=529, result="Overloaded")
    with pytest.raises(llm_providers.TransportError):
        claude_cli.chat("claude-sonnet-5-6", "s", "u")
    cli["out"] = subprocess.TimeoutExpired(["claude"], 600)
    with pytest.raises(llm_providers.TransportError, match="longer than"):
        claude_cli.chat("claude-sonnet-5-6", "s", "u")


def test_missing_cli_and_garbage_output_are_provider_errors(cli, monkeypatch):
    cli["out"] = "not json"
    with pytest.raises(llm_providers.ProviderError, match="unreadable"):
        claude_cli.chat("claude-sonnet-5-6", "s", "u")
    monkeypatch.setattr(claude_cli, "binary", lambda: None)
    with pytest.raises(llm_providers.ProviderError, match="isn't installed"):
        claude_cli.chat("claude-sonnet-5-6", "s", "u")


def test_single_object_output_from_older_cli_versions(cli):
    cli["out"] = json.dumps({"type": "result", "is_error": False, "result": "old style"})
    assert claude_cli.chat("claude-haiku-5-5", "s", "u").content == "old style"


# ---------- plan meters and the guard ----------

USAGE_TEXT = """You are currently using your subscription to power your Claude Code usage

Current session: 47% used · resets Nov 10, 5:39pm (Europe/Paris)
Current week (all models): 39% used · resets Nov 16, 9:59am (Europe/Paris)
Current week (Fable): 74% used · resets Nov 16, 9:59am (Europe/Paris)
"""


def test_parse_usage_reads_both_meters_and_their_resets():
    u = claude_cli.parse_usage(USAGE_TEXT)
    assert u["session_pct"] == 47 and u["week_pct"] == 39
    week = datetime.fromisoformat(u["week_resets_at"])
    assert (week.month, week.day) == (11, 16)
    assert claude_cli.parse_usage("Logged in with an API key") is None


def test_parse_usage_reads_resets_behind_the_elapsed_part():
    """Since December 2026 the CLI says how far into the window it is, between
    the percentage and the reset. A line without a reset keeps its percentage
    and never borrows the next line's time."""
    u = claude_cli.parse_usage(
        "Current session: 5% used · 59m of 5h · resets Dec 22, 1:20pm (Europe/Paris)\n"
        "Current week (all models): 14% used · day 4 of 7 · resets Dec 25, 10pm (Europe/Paris)\n"
    )
    assert u["session_pct"] == 5 and u["week_pct"] == 14
    session = datetime.fromisoformat(u["session_resets_at"])
    week = datetime.fromisoformat(u["week_resets_at"])
    assert (session.month, session.day, session.hour, session.minute) == (12, 22, 12, 20)
    assert (week.month, week.day, week.hour) == (12, 25, 21)

    u = claude_cli.parse_usage(
        "Current session: 0% used · 0m of 5h\n"
        "Current week (all models): 14% used · resets Dec 25, 10pm (Europe/Paris)\n"
    )
    assert u["session_pct"] == 0 and u["session_resets_at"] is None
    assert u["week_resets_at"] is not None


def test_parse_reset_handles_time_only_and_year_rollover():
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    jan = claude_cli.parse_reset("resets Jan 2, 10am (Europe/Paris)", now)
    assert (jan.year, jan.month, jan.day, jan.hour) == (2027, 1, 2, 9)  # 10:00 CET
    later = claude_cli.parse_reset("resets 5pm (Europe/Paris)", now)
    assert later > now and later.hour == 16
    assert claude_cli.parse_reset("no time here", now) is None


def test_check_budget_stands_down_at_the_threshold(monkeypatch):
    ages = []
    monkeypatch.setattr(claude_cli, "read_usage", lambda max_age: ages.append(max_age) or {
        "session_pct": 80, "session_resets_at": None, "week_pct": 10, "week_resets_at": None})
    with pytest.raises(llm_providers.RateLimitError, match="5-hour usage is at 80%"):
        claude_cli.check_budget(80, 85)
    claude_cli.check_budget(81, 85)  # under the line
    claude_cli.check_budget(0, 0)  # guard off
    assert set(ages) == {claude_cli.GUARD_TTL_SECONDS}  # fresher than the card's


def test_check_budget_never_blocks_on_an_unreadable_meter(monkeypatch):
    monkeypatch.setattr(claude_cli, "read_usage", lambda max_age: None)
    claude_cli.check_budget(1, 1)


def test_read_usage_runs_the_usage_command_and_caches(cli):
    cli["out"] = USAGE_TEXT
    assert claude_cli.read_usage()["session_pct"] == 47
    assert claude_cli.read_usage()["week_pct"] == 39
    assert len(cli["calls"]) == 1
    assert cli["calls"][0][0][1:3] == ["-p", "/usage"]


def test_read_usage_lets_one_worker_refresh_while_the_others_wait(cli, monkeypatch):
    """8 sweep workers hitting an expired cache together start ONE /usage."""
    import threading

    cli["out"] = USAGE_TEXT
    release = threading.Event()
    real_run = claude_cli.subprocess.run

    def slow_run(cmd, **kwargs):
        release.wait(5)
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(claude_cli.subprocess, "run", slow_run)
    results = []
    threads = [threading.Thread(target=lambda: results.append(claude_cli.read_usage(max_age=60)))
               for _ in range(8)]
    for t in threads:
        t.start()
    release.set()
    for t in threads:
        t.join(5)
    assert len(cli["calls"]) == 1
    assert [r["session_pct"] for r in results] == [47] * 8


def test_width_matches_the_cli_slots():
    assert news_sweep.WORKERS_MAX == claude_cli.MAX_PARALLEL == 8


# ---------- switches, search and fetch ----------


def _enable(db, **extra):
    for key, value in {"llm_enabled": "1", "news_web_enabled": "1", **extra}.items():
        db.add(Setting(key=key, value=value))
    db.commit()


def test_search_and_fetch_use_the_free_feeds(db_session, monkeypatch):
    _enable(db_session)
    monkeypatch.setattr(news_sources, "search", lambda q, max_results, name: [
        {"url": "https://a", "title": "A", "content": "", "published": None, "name": name}])
    monkeypatch.setattr(news_sources, "fetch", lambda url: {"title": "T", "content": url})
    hits = llm_providers.web_search(db_session, "q", max_results=3, name="Acme")
    assert hits[0]["name"] == "Acme"
    assert llm_providers.web_fetch(db_session, "https://a")["content"] == "https://a"


def test_search_respects_the_web_switch(db_session):
    _enable(db_session, news_web_enabled="")
    with pytest.raises(llm_providers.ProviderError, match="web search is disabled"):
        llm_providers.web_search(db_session, "q")


def test_check_budget_passes_the_settings_thresholds(db_session, monkeypatch):
    seen = []
    # The guard also takes the pause-on-unreadable switch (off by default);
    # test_stage6_guard_rails covers it.
    monkeypatch.setattr(
        claude_cli, "check_budget", lambda s, w, pause_unreadable=False: seen.append((s, w))
    )
    llm_providers.check_budget(db_session)
    db_session.add(Setting(key="claude_guard_session_pct", value="60"))
    db_session.commit()
    llm_providers.check_budget(db_session)
    assert seen == [(80, 85), (60, 85)]


# ---------- Settings ----------


def test_settings_offer_the_claude_models_and_store_plain_picks(db_session):
    out = read_settings(db_session)
    assert list(out.supported_models) == claude_cli.MODELS
    assert out.supported_models["claude-opus-5-6"] == claude_cli.EFFORT_LEVELS
    assert (out.news_model, out.advisor_model, out.ask_model) == (
        "claude-haiku-5-5", "claude-sonnet-5-6", "claude-opus-5-6")
    assert (out.news_web_enabled, out.llm_enabled) == (False, False)

    out = update_settings(SettingsUpdate(news_model="claude-sonnet-5-6", news_think="low",
                                         news_web_enabled=True, llm_enabled=True), db_session)
    assert (out.news_model, out.news_think) == ("claude-sonnet-5-6", "low")
    assert db_session.get(Setting, "news_model").value == "claude-sonnet-5-6"
    assert (out.news_web_enabled, out.llm_enabled) == (True, True)
    out = update_settings(SettingsUpdate(news_model="", llm_enabled=False), db_session)
    assert out.news_model == "claude-haiku-5-5" and out.llm_enabled is False  # back to default


def test_settings_reject_unknown_models_and_levels(db_session):
    with pytest.raises(HTTPException, match="Claude models"):
        update_settings(SettingsUpdate(advisor_model="kimi-k3"), db_session)
    with pytest.raises(HTTPException):
        update_settings(SettingsUpdate(advisor_think="off"), db_session)  # no "off" on Claude


def test_guard_thresholds_round_trip(db_session):
    out = read_settings(db_session)
    assert (out.claude_guard_session_pct, out.claude_guard_week_pct) == (80, 85)
    out = update_settings(
        SettingsUpdate(claude_guard_session_pct=60, claude_guard_week_pct=0), db_session)
    assert (out.claude_guard_session_pct, out.claude_guard_week_pct) == (60, 0)


def test_stale_picks_fall_back_to_the_scope_defaults(db_session):
    # e.g. an Ollama-era name left behind, or a level Claude doesn't offer
    db_session.add(Setting(key="advisor_model", value="kimi-k3"))
    db_session.add(Setting(key="advisor_think", value="off"))
    db_session.add(Setting(key="ask_model", value="claude-sonnet-5-6"))
    db_session.commit()
    assert llm_catalog.model_config(db_session, "advisor") == ("claude-sonnet-5-6", "high")
    assert llm_catalog.resolve_model(db_session, "ask") == "claude-sonnet-5-6"


# ---------- free news feeds ----------

RSS = """<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel>
<item><title>Acme beats estimates</title>
<link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3a%2f%2fnews.example.com%2facme-beats&amp;c=1</link>
<description>Acme raised guidance.</description><pubDate>Fri, 13 Nov 2026 09:30:00 GMT</pubDate></item>
<item><title>Acme on MSN</title>
<link>https://www.msn.com/en-us/money/markets/acme-on-msn/ar-AA1abcDE</link>
<description>Syndicated.</description><pubDate>Thu, 12 Nov 2026 18:00:00 GMT</pubDate></item>
</channel></rss>"""


class _Resp:
    def __init__(self, status=200, text="", ctype="text/html", url="https://x", data=None):
        self.status_code, self.text, self.url = status, text, url
        self.content = text.encode()
        self.headers = {"content-type": ctype}
        self._data = data

    def json(self):
        return self._data


def test_short_name_drops_legal_suffixes():
    assert news_sources.short_name("CSCO Holding N.V.") == "CSCO"
    assert news_sources.short_name("Iberdrola, S.A.") == "Iberdrola"
    assert news_sources.short_name("Microsoft Corporation") == "Microsoft"
    assert news_sources.short_name("Novo Nordisk A/S") == "Novo Nordisk"


def test_bing_rss_unwraps_links_and_dates_items(monkeypatch):
    urls = []
    monkeypatch.setattr(news_sources.httpx, "get",
                        lambda url, **kw: urls.append(url) or _Resp(text=RSS, ctype="application/rss+xml"))
    hits = news_sources.search("market today", max_results=5)
    assert urls[0].startswith("https://www.bing.com/news/search?q=market+today")
    assert hits[0]["url"] == "https://news.example.com/acme-beats"
    assert hits[0]["published"] == datetime(2026, 11, 13, 9, 30, tzinfo=timezone.utc)
    assert hits[0]["content"] == "Acme raised guidance."


def test_search_by_name_interleaves_yahoo_and_survives_one_failure(monkeypatch):
    monkeypatch.setattr(news_sources, "_bing", lambda q, n: [
        {"url": "https://b/1", "title": "b1"}, {"url": "https://same", "title": "b2"}])
    monkeypatch.setattr(news_sources, "_yahoo", lambda name, n: [
        {"url": "https://y/1", "title": "y1"}, {"url": "https://same", "title": "dup"}])
    hits = news_sources.search("ACME Acme Corp stock news", max_results=3, name="Acme Corp")
    assert [h["url"] for h in hits] == ["https://b/1", "https://y/1", "https://same"]

    def down(*a):
        raise llm_providers.TransportError("down")

    monkeypatch.setattr(news_sources, "_yahoo", down)
    assert len(news_sources.search("q", max_results=5, name="Acme")) == 2
    monkeypatch.setattr(news_sources, "_bing", down)
    with pytest.raises(llm_providers.TransportError, match="News search failed"):
        news_sources.search("q", max_results=5, name="Acme")


# Distinct paragraphs: trafilatura drops repeated text as boilerplate.
ARTICLE = "<html><head><title>Acme beats</title></head><body><article><h1>Acme beats</h1>" + "".join(
    f"<p>Paragraph {i}: Acme Widgets reported revenue well ahead of what analysts expected "
    f"in segment {i}, and management raised its outlook for the full year by {i} points.</p>"
    for i in range(1, 7)) + "</article></body></html>"


def _serve_pages(monkeypatch, answer):
    """Article pages stream through news_sources' own transport (redirects
    by hand, every host vetted), not httpx.get: route it to ``answer``
    (request -> httpx.Response, or an exception to raise) with a resolver
    that calls every host public."""
    def handler(request):
        out = answer(request)
        if isinstance(out, BaseException):
            raise out
        return out

    monkeypatch.setattr(news_sources, "_transport", lambda vetted: httpx.MockTransport(handler))
    monkeypatch.setattr(news_sources, "_resolve", lambda host, port: ["93.184.216.34"])


def _page(status=200, text="", ctype="text/html"):
    return httpx.Response(status, headers={"content-type": ctype}, content=text.encode())


def test_fetch_extracts_article_text(monkeypatch):
    _serve_pages(monkeypatch, lambda request: _page(text=ARTICLE))
    page = news_sources.fetch("https://news.example.com/acme-beats")
    assert "raised its outlook" in page["content"] and page["title"] == "Acme beats"


def test_fetch_reads_msn_through_its_content_feed(monkeypatch):
    urls = []

    def fake_get(url, **kw):
        urls.append(url)
        return _Resp(data={"title": "Acme on MSN", "body": ARTICLE}, ctype="application/json")

    monkeypatch.setattr(news_sources.httpx, "get", fake_get)
    page = news_sources.fetch("https://www.msn.com/en-us/money/markets/acme-on-msn/ar-AA1abcDE")
    assert urls == ["https://assets.msn.com/content/view/v2/Detail/en-us/AA1abcDE"]
    assert page["title"] == "Acme on MSN" and "raised its outlook" in page["content"]


def test_fetch_failures_split_into_passing_and_permanent(monkeypatch):
    _serve_pages(monkeypatch, lambda request: _page(status=429))
    with pytest.raises(llm_providers.RateLimitError):
        news_sources.fetch("https://a")
    _serve_pages(monkeypatch, lambda request: _page(status=403))
    with pytest.raises(llm_providers.ProviderError) as err:
        news_sources.fetch("https://a")
    assert not isinstance(err.value, llm_providers.TransportError)
    _serve_pages(monkeypatch, lambda request: _page(text="<html><body><p>Subscribe.</p></body></html>"))
    with pytest.raises(llm_providers.ProviderError, match="no readable article"):
        news_sources.fetch("https://a")

    _serve_pages(monkeypatch, lambda request: httpx.ConnectError("no route"))
    with pytest.raises(llm_providers.TransportError):
        news_sources.fetch("https://a")


def test_aggregate_stores_the_feeds_publish_dates(db_session, monkeypatch, stub_market):
    _enable(db_session)
    when = datetime(2026, 11, 13, 9, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(news_sources, "search", lambda q, max_results, name: [
        {"url": "https://n/1", "title": "t", "content": "snippet", "published": when}])
    monkeypatch.setattr(news_sources, "fetch", lambda url: {"title": "T", "content": "body " * 80})
    news.aggregate(db_session, "AAPL")
    article = news.list_articles(db_session, "AAPL")[0]
    assert article.published_at.replace(tzinfo=timezone.utc) == when


# ---------- the sweep's guard ----------


def test_usage_guard_pauses_the_sweep_at_once_with_its_reason(monkeypatch):
    news_sweep._stop.clear()
    news_sweep._pause.clear()
    calls = []
    monkeypatch.setattr(news, "aggregate", lambda db, t: calls.append(t) or {
        "found": 0, "added": 0, "failed": 0})
    monkeypatch.setattr(news, "analyze", lambda db, t: pytest.fail("analyzed past the guard"))

    def over(db):
        raise llm_providers.RateLimitError(
            "Claude 5-hour usage is at 81% — paused.", retry_after=7200.0)

    monkeypatch.setattr(llm_providers, "check_budget", over)
    news_sweep._init_state(["AAPL", "MSFT"], "claude-haiku-5-5", "medium")
    try:
        news_sweep._process()
        snap = news_sweep.snapshot()
        assert snap["state"] == "paused_rate_limited"
        assert snap["message"].startswith("Paused — Claude 5-hour usage is at 81%")
        assert calls == ["AAPL"]  # stood down before MSFT
    finally:
        news_sweep._pause.clear()
        news_sweep._state = news_sweep.SweepState()
