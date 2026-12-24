"""chat() must surface a length-truncation so a cut-off report/brief is not
stored and read as if complete (the reasoning shares the output budget);
chat_degrading retries once, cheaper; the AI and web switches gate every call
with a friendly message."""
import pytest

from app.models import Setting
from app.services import claude_cli, llm_providers


def _stub(monkeypatch, result: llm_providers.ChatResult):
    monkeypatch.setattr(llm_providers, "require_llm", lambda db: None)
    monkeypatch.setattr(claude_cli, "chat", lambda *a, **k: result)


def test_truncated_free_text_gets_a_visible_marker(monkeypatch):
    _stub(monkeypatch, llm_providers.ChatResult("half a sentence", done_reason="length"))
    out = llm_providers.chat(None, "m", "sys", "user")
    assert out.startswith("half a sentence")
    assert "output truncated" in out


def test_structured_output_is_not_marked(monkeypatch):
    # A marker would corrupt JSON; schema callers already parse defensively.
    _stub(monkeypatch, llm_providers.ChatResult('{"partial":', done_reason="length"))
    out = llm_providers.chat(None, "m", "sys", "user", schema={"type": "object"})
    assert out == '{"partial":'


def test_clean_completion_is_untouched(monkeypatch):
    _stub(monkeypatch, llm_providers.ChatResult("all done", done_reason="stop"))
    assert llm_providers.chat(None, "m", "sys", "user") == "all done"


def test_chat_full_passes_through_and_floors_the_timeout(monkeypatch):
    """Structured callers must be able to tell a cut-off answer from a clean
    one — chat() flattens that away by design. Every call gets at least the
    floor timeout: callers size theirs for short calls."""
    seen = {}

    def fake(model, system, user, **kwargs):
        seen.update(kwargs, model=model)
        return llm_providers.ChatResult("Let me think… {", done_reason="length", thinking_chars=40)

    monkeypatch.setattr(llm_providers, "require_llm", lambda db: None)
    monkeypatch.setattr(claude_cli, "chat", fake)
    res = llm_providers.chat_full(
        None, "claude-haiku-5-5", "sys", "user", schema={"type": "object"}, think="max", timeout=30
    )
    assert res.truncated and res.done_reason == "length" and res.thinking_chars == 40
    assert seen["model"] == "claude-haiku-5-5" and seen["think"] == "max"
    assert seen["timeout"] == llm_providers.MIN_TIMEOUT_SECONDS
    # chat() itself still returns the schema answer unmarked.
    assert llm_providers.chat(None, "m", "sys", "user", schema={"type": "object"}) == "Let me think… {"


def _script_chat(monkeypatch, answers):
    """Scripted llm_providers.chat: answers consumed in order, exceptions raised."""
    kwargs_seen = []

    def fake_chat(db, model, system, user, **kwargs):
        kwargs_seen.append(kwargs)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(llm_providers, "chat", fake_chat)
    return kwargs_seen


def test_chat_degrading_retries_a_timeout_once_at_the_cheap_level(monkeypatch):
    seen = _script_chat(
        monkeypatch, [llm_providers.TransportError("timed out"), "answer"]
    )
    out = llm_providers.chat_degrading(
        None, "m", "max", "sys", "usr", usable=bool, label="t", timeout=42.0
    )
    assert out == "answer"
    assert [k["think"] for k in seen] == ["max", "low"]
    assert all(k["timeout"] == 42.0 for k in seen)


def test_chat_degrading_unusable_twice_is_none_and_quota_propagates(monkeypatch):
    seen = _script_chat(monkeypatch, ["", "  "])
    assert llm_providers.chat_degrading(
        None, "m", True, "sys", "usr", usable=lambda a: bool(a.strip()), label="t"
    ) is None
    assert [k["think"] for k in seen] == [True, False]  # boolean thinking -> off

    _script_chat(monkeypatch, [llm_providers.RateLimitError("plan limit"), "never"])
    with pytest.raises(llm_providers.RateLimitError):
        llm_providers.chat_degrading(None, "m", "high", "sys", "usr", usable=bool, label="t")


def test_require_llm_needs_the_switch_and_the_cli(db_session, monkeypatch):
    with pytest.raises(llm_providers.ProviderError, match="AI analysis is disabled"):
        llm_providers.require_llm(db_session)
    db_session.add(Setting(key="llm_enabled", value="1"))
    db_session.flush()
    llm_providers.require_llm(db_session)  # conftest's stand-in CLI counts as installed
    assert llm_providers.llm_status(db_session) == (True, True)
    monkeypatch.setattr(claude_cli, "binary", lambda: None)
    assert llm_providers.llm_status(db_session) == (True, False)
    with pytest.raises(llm_providers.ProviderError, match="isn't installed"):
        llm_providers.require_llm(db_session)


def test_web_search_and_fetch_need_the_web_switch(db_session):
    assert llm_providers.web_enabled(db_session) is False
    with pytest.raises(llm_providers.ProviderError, match="web search is disabled"):
        llm_providers.web_search(db_session, "q")
    with pytest.raises(llm_providers.ProviderError, match="web search is disabled"):
        llm_providers.web_fetch(db_session, "https://example.com/a")
